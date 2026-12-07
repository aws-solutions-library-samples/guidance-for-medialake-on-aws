"""``RenderPort`` over AWS Elemental MediaConvert (segment clips for downloads).

Jobs go on the downloads' own MediaConvert queue, run as the downloads' render role
(read: connector and media buckets; write: the downloads bucket only), and carry
``download_job_id`` in their user metadata. That key is what routes their completion
events to the downloads queue and keeps them away from the pipelines' async-job router.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from domain.download_ports import RenderError, RenderRejectedError

ENV_ENDPOINT = "DOWNLOADS_MEDIACONVERT_ENDPOINT"
ENV_QUEUE_ARN = "DOWNLOADS_MEDIACONVERT_QUEUE_ARN"
ENV_ROLE_ARN = "DOWNLOADS_RENDER_ROLE_ARN"

#: MediaConvert's own refusals: the request is wrong, so a retry would be refused too.
_PERMANENT = frozenset({"BadRequestException", "NotFoundException", "ForbiddenException"})


class MediaConvertRender:
    def __init__(self, *, endpoint: str, queue_arn: str, role_arn: str) -> None:
        self._endpoint = endpoint
        self._queue_arn = queue_arn
        self._role_arn = role_arn
        self._client: Any = None

    @classmethod
    def from_env(cls) -> MediaConvertRender | None:
        queue = os.environ.get(ENV_QUEUE_ARN, "").strip()
        role = os.environ.get(ENV_ROLE_ARN, "").strip()
        if not queue or not role:
            return None
        return cls(
            endpoint=os.environ.get(ENV_ENDPOINT, "").strip(), queue_arn=queue, role_arn=role
        )

    def _mc(self) -> Any:
        if self._client is None:
            kwargs: dict = {
                "config": Config(retries={"max_attempts": 8, "mode": "adaptive"}),
            }
            if self._endpoint:
                kwargs["endpoint_url"] = self._endpoint
            self._client = boto3.client("mediaconvert", **kwargs)
        return self._client

    @staticmethod
    def _error(exc: ClientError) -> RenderError:
        code = exc.response.get("Error", {}).get("Code", "")
        message = exc.response.get("Error", {}).get("Message", "") or code
        if code in _PERMANENT:
            return RenderRejectedError(message)
        return RenderError(message)

    def submit(self, settings: dict, *, token: str, user_metadata: dict[str, str]) -> str:
        try:
            resp = self._mc().create_job(
                Role=self._role_arn,
                Queue=self._queue_arn,
                Settings=settings,
                ClientRequestToken=token,
                UserMetadata=user_metadata,
                StatusUpdateInterval="SECONDS_60",
                Tags={"medialake:feature": "downloads"},
            )
        except ClientError as exc:
            raise self._error(exc) from exc
        return str(resp["Job"]["Id"])

    def status(self, job_id: str) -> tuple[str, str]:
        try:
            job = self._mc().get_job(Id=job_id)["Job"]
        except ClientError as exc:
            raise self._error(exc) from exc
        return str(job.get("Status") or ""), str(job.get("ErrorMessage") or "")

    def cancel(self, job_id: str) -> None:
        try:
            self._mc().cancel_job(Id=job_id)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("ConflictException", "NotFoundException"):
                return  # already finished or gone: nothing to cancel
            raise self._error(exc) from exc
