"""
Shared writer for the CLI commands that stream a core into a local file.

The core arrives as a stream of msgpack messages. Opening the target file
before the stream is complete destroys whatever was there and leaves a
truncated core behind if the stream fails, so the messages go to a
sibling file that only replaces the target once the whole stream arrived.
"""

import os


class CoreFetchError(Exception):
    """The service reported an error instead of the rest of the core."""


def write_core(output, responses, writers):
    """Write a streamed core to output, or leave the existing file alone.

    writers maps a response key to the function that packs it into the file.
    Returns how many messages of each kind were written. Raises
    CoreFetchError if the service reports an error, and whatever the stream
    itself raised if it fails part way.
    """

    part = f"{output}.part"
    counts = {key: 0 for key in writers}

    try:
        with open(part, "wb") as f:
            for response in responses:

                error = response.get("error")
                if error:
                    raise CoreFetchError(
                        f"{error.get('type', 'unknown')}: "
                        f"{error.get('message', 'Unknown error')}"
                    )

                for key, write in writers.items():
                    if key in response:
                        counts[key] += 1
                        write(f, response[key])

        os.replace(part, output)

    finally:
        if os.path.exists(part):
            os.remove(part)

    return counts
