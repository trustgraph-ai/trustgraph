"""
Base class for remote action services.

Remote action services are standalone services that implement
execution capabilities outside a flow.  They receive typed inputs
via the streaming protocol and return typed artifacts.

Subclasses declare inputs/outputs ports and implement either:
  - process(invocation, inputs) for simple buffered services
  - on_input/on_inputs_complete for streaming services
"""

from __future__ import annotations

from argparse import ArgumentParser

import asyncio
import json
import logging
from prometheus_client import Counter

from .. schema import RemoteActionRequest, RemoteActionResponse, Error
from .. schema.core.topic import queue
from .. exceptions import TooManyRequests
from . async_processor import AsyncProcessor
from . remote_action_invocation import RemoteActionInvocation

logger = logging.getLogger(__name__)

default_topic = "action"
DEFAULT_IDLE_TIMEOUT = 90


def _validate_idle_timeout(idle_timeout):
    if (
        isinstance(idle_timeout, bool)
        or not isinstance(idle_timeout, int)
        or idle_timeout <= 0
    ):
        raise ValueError(
            f"idle_timeout must be a positive integer, "
            f"got {idle_timeout!r}"
        )
    return idle_timeout


class RemoteActionService(AsyncProcessor):

    inputs = {}
    outputs = {}

    def __init__(self, **params):

        idle_timeout = _validate_idle_timeout(
            params.get("idle_timeout", DEFAULT_IDLE_TIMEOUT),
        )

        super(RemoteActionService, self).__init__(**params)

        self.id = params.get("id")
        self._topic = params.get("topic", default_topic)

        self._consumer_reg = None
        self._producer_handle = None

        self._buffers = {}
        self._invocations = {}
        self._timers = {}
        self._idle_timeout = idle_timeout

        if not hasattr(__class__, "remote_action_metric"):
            __class__.remote_action_metric = Counter(
                'tg_remote_action_invocation_total',
                'Remote action service invocation count',
                ["processor"],
            )

    async def start(self):
        await super(RemoteActionService, self).start()

        request_topic = queue(self._topic, cls='request')
        response_topic = queue(self._topic, cls='response')

        logger.info(
            f"Remote action service topics: "
            f"request={request_topic}, response={response_topic}"
        )

        self._producer_handle = await self.sender_pool.add_producer(
            topic=response_topic,
            schema=RemoteActionResponse,
        )

        async def handler(message):
            await self.on_request(message)

        self._consumer_reg = await self.receiver_pool.add_consumer(
            topic=request_topic,
            subscription=f"{self.id}-request",
            schema=RemoteActionRequest,
            handler=handler,
        )

        logger.info(f"Remote action service {self.id} started")

    async def on_request(self, msg):

        msg_id = None
        request = None

        try:

            request = msg.value()
            msg_id = msg.properties().get("id", "unknown")
            key = (request.run_id, request.step_id)

            if key not in self._invocations:

                async def sender(response):
                    await self._producer_handle.send(
                        response, properties={"id": msg_id},
                    )

                invocation = RemoteActionInvocation(
                    run_id=request.run_id,
                    step_id=request.step_id,
                    user_context=request.user_context,
                    input_ports=self.inputs,
                    output_ports=self.outputs,
                    sender=sender,
                    parent_uri=request.parent_uri or "",
                )

                self._invocations[key] = invocation

                logger.info(
                    f"New invocation for "
                    f"run {request.run_id} step {request.step_id}"
                )

            invocation = self._invocations[key]

            await self._deliver_inputs(invocation, request)

            if request.inputs_complete:
                invocation._mark_inputs_complete()
                await self.on_inputs_complete(invocation)

                __class__.remote_action_metric.labels(
                    processor=self.id,
                ).inc()

            self._reset_timer(key)

            if invocation.all_outputs_closed:
                self._teardown(key)

        except TooManyRequests:
            raise

        except Exception as e:

            logger.error(
                f"Exception in remote action service: {e}",
                exc_info=True,
            )

            await self._producer_handle.send(
                RemoteActionResponse(
                    run_id=request.run_id if request else "",
                    step_id=request.step_id if request else "",
                    error=Error(
                        type="remote-action-error",
                        message=str(e),
                    ),
                    is_final=True,
                ),
                properties={"id": msg_id or "unknown"},
            )

            key = (
                (request.run_id, request.step_id)
                if request else None
            )
            if key:
                self._teardown(key)

    async def _deliver_inputs(self, invocation, request):

        if request.port:
            inputs = (
                json.loads(request.inputs) if request.inputs
                else None
            )
            artifact = None
            if isinstance(inputs, dict) and "artifact" in inputs:
                artifact = inputs["artifact"]
            elif inputs is not None:
                artifact = inputs

            invocation._mark_input(request.port, request.is_final)
            await self.on_input(
                invocation, request.port, artifact,
                request.is_final,
            )

        elif request.inputs:
            inputs = json.loads(request.inputs)

            for port_name, entry in inputs.items():
                if isinstance(entry, dict) and "artifact" in entry:
                    artifact = entry["artifact"]
                else:
                    artifact = entry

                invocation._mark_input(port_name, True)
                await self.on_input(
                    invocation, port_name, artifact, True,
                )

            request.inputs_complete = True

    async def on_input(self, invocation, port, artifact, is_final):
        key = (invocation.run_id, invocation.step_id)

        if key not in self._buffers:
            self._buffers[key] = {}

        buf = self._buffers[key]
        if port not in buf:
            buf[port] = []

        if artifact is not None:
            buf[port].append(artifact)

    async def on_inputs_complete(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        inputs = self._buffers.pop(key, {})

        result = await self.process(invocation, inputs)
        if result is not None:
            for port_name, artifact_data in result.items():
                await invocation.send(
                    port_name, artifact_data, is_final=True,
                )
        if not invocation.all_outputs_closed:
            await invocation.close()

    async def on_timeout(self, invocation):
        key = (invocation.run_id, invocation.step_id)
        self._buffers.pop(key, None)

    async def process(self, invocation, inputs):
        raise NotImplementedError(
            "Subclasses must implement process() or override "
            "on_inputs_complete()"
        )

    def _reset_timer(self, key):
        old = self._timers.pop(key, None)
        if old:
            old.cancel()

        self._timers[key] = asyncio.get_event_loop().call_later(
            self._idle_timeout,
            lambda: asyncio.ensure_future(
                self._on_timeout(key),
            ),
        )

    async def _on_timeout(self, key):
        invocation = self._invocations.get(key)
        if invocation is None:
            return

        logger.warning(
            f"Invocation timeout: run={invocation.run_id} "
            f"step={invocation.step_id}"
        )

        try:
            await self.on_timeout(invocation)
        except Exception as e:
            logger.error(f"Error in on_timeout handler: {e}")

        if not invocation.all_outputs_closed:
            try:
                await self._producer_handle.send(
                    RemoteActionResponse(
                        error=Error(
                            type="timeout",
                            message=(
                                f"Invocation timed out after "
                                f"{self._idle_timeout}s"
                            ),
                        ),
                        run_id=invocation.run_id,
                        step_id=invocation.step_id,
                        is_final=True,
                    ),
                    properties={"id": "timeout"},
                )
            except Exception as e:
                logger.error(
                    f"Error sending timeout response: {e}"
                )

        self._teardown(key)

    def _teardown(self, key):
        self._invocations.pop(key, None)
        self._buffers.pop(key, None)
        timer = self._timers.pop(key, None)
        if timer:
            timer.cancel()

    @staticmethod
    def add_args(parser: ArgumentParser) -> None:

        AsyncProcessor.add_args(parser)

        parser.add_argument(
            '-t', '--topic',
            default=default_topic,
            help=f'Topic name for request/response '
                 f'(default: {default_topic})'
        )

        parser.add_argument(
            '--idle-timeout',
            type=int,
            default=DEFAULT_IDLE_TIMEOUT,
            help=(
                'Invocation idle timeout in seconds '
                f'(default: {DEFAULT_IDLE_TIMEOUT})'
            ),
        )
