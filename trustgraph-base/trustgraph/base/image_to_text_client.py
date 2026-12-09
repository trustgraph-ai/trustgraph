
from dataclasses import dataclass
from typing import Optional

from . request_response_spec import RequestResponseSpec
from .. schema import ImageToTextRequest, ImageToTextResponse


@dataclass
class ImageToTextResult:
    description: Optional[str]
    in_token: Optional[int] = None
    out_token: Optional[int] = None
    model: Optional[str] = None


class ImageToTextClient:

    async def describe_image(
        self, image, mime_type, prompt="", system="", timeout=300,
    ):

        resp = await self.request(
            ImageToTextRequest(
                image=image,
                mime_type=mime_type,
                prompt=prompt,
                system=system,
            ),
            timeout=timeout,
        )

        if resp.error:
            raise RuntimeError(resp.error.message)

        return ImageToTextResult(
            description=resp.description,
            in_token=resp.in_token,
            out_token=resp.out_token,
            model=resp.model,
        )


class ImageToTextClientSpec(RequestResponseSpec):
    def __init__(
            self, request_name, response_name, optional=False,
    ):
        super(ImageToTextClientSpec, self).__init__(
            request_name=request_name,
            request_schema=ImageToTextRequest,
            response_name=response_name,
            response_schema=ImageToTextResponse,
            impl=ImageToTextClient,
            optional=optional,
        )
