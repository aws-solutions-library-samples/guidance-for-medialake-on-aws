"""Which SageMaker endpoint instance types the home region offers, and at what rate (previews)."""

from __future__ import annotations

from typing import Any

import boto3

__all__ = ["EcrImageSizes", "PriceListPricing", "ServiceQuotaOffering", "first_tier_price"]

# ListServiceQuotas returns 20 per page by default and allows at most 100. SageMaker has
# ~2400 quotas, so the default takes ~126 calls (~18 s) and 100 takes ~26 calls (~5 s).
_QUOTAS_PAGE_SIZE = 100


class ServiceQuotaOffering:
    """Offered iff the region lists the ``<type> for endpoint usage`` quota.

    Service Quotas lists an endpoint quota for exactly the instance types SageMaker hosting
    offers in the region (eu-west-1 lists ``ml.g6.2xlarge`` but not ``ml.g6e.xlarge``). A read
    failure is unknown, never a refusal. The list is read once per container.
    """

    def __init__(self, client: Any = None, sagemaker: Any = None) -> None:
        self._client = client
        self._names: frozenset[str] | None = None
        self._quotas: dict[str, dict[str, Any]] = {}
        self._failed = False
        self._sagemaker = sagemaker

    def _quota_names(self) -> frozenset[str] | None:
        if self._names is None and not self._failed:
            try:
                client = self._client or boto3.client("service-quotas")
                names: set[str] = set()
                quotas: dict[str, dict[str, Any]] = {}
                token = None
                while True:
                    page = client.list_service_quotas(
                        ServiceCode="sagemaker",
                        MaxResults=_QUOTAS_PAGE_SIZE,
                        **({"NextToken": token} if token else {}),
                    )
                    names |= {q.get("QuotaName", "") for q in page.get("Quotas", [])}
                    quotas.update({q.get("QuotaName", ""): q for q in page.get("Quotas", [])})
                    token = page.get("NextToken")
                    if not token:
                        break
                self._names = frozenset(names)
                self._quotas = quotas
            except Exception:  # noqa: BLE001 - unknown, never guessed
                self._failed = True
        return self._names

    def offered(self, instance_types: list[str]) -> dict[str, bool | None]:
        names = self._quota_names()
        return {
            t: (None if names is None else f"{t} for endpoint usage" in names)
            for t in instance_types
        }

    def headroom(self, instance_types: list[str]) -> dict[str, int | None]:
        """Per type: endpoint quota minus instances live endpoints hold (None: unknown)."""
        from ..drivers.sagemaker_async.quota_cost import endpoint_headroom  # noqa: PLC0415

        if self._quota_names() is None:
            return dict.fromkeys(instance_types)
        sagemaker = self._sagemaker or boto3.client("sagemaker")
        return endpoint_headroom(None, sagemaker, instance_types, quotas=self._quotas)


def first_tier_price(price_list: list[Any], *, unit: str | None = None) -> float | None:
    """The on-demand USD price of the first tier (``beginRange`` 0) in a ``PriceList``.

    S3 storage is tiered; the first tier is the rate for anything under 50 TB, which is what
    one model's bundle costs. A list with no positive price is ``None``.
    """
    import json  # noqa: PLC0415

    for raw in price_list:
        product = json.loads(raw) if isinstance(raw, str) else raw
        for term in product.get("terms", {}).get("OnDemand", {}).values():
            for dim in term.get("priceDimensions", {}).values():
                if unit is not None and dim.get("unit") != unit:
                    continue
                if str(dim.get("beginRange", "0")) not in ("0", "0.0"):
                    continue
                try:
                    price = float(dim.get("pricePerUnit", {}).get("USD"))
                except (TypeError, ValueError):
                    continue
                if price > 0:
                    return price
    return None


class PriceListPricing:
    """The on-demand USD hourly hosting rate from the AWS Price List, cached per type.

    The Price List API answers in us-east-1 for every region. A rate that cannot be read is
    ``None`` ("unpriced"), never a guess.
    """

    def __init__(self, region: str, client: Any = None) -> None:
        self._region = region
        self._client = client
        self._rates: dict[tuple[str, ...], float | None] = {}

    def hourly_rate(self, instance_type: str, *, region: str | None = None) -> float | None:
        key = (region or self._region, instance_type)
        if key not in self._rates:
            self._rates[key] = self._read(instance_type, key[0])
        return self._rates[key]

    def _products(self, service: str, filters: dict[str, str]) -> list[Any]:
        client = self._client or boto3.client("pricing", region_name="us-east-1")
        products: list[Any] = []
        token = None
        while True:
            page = client.get_products(
                ServiceCode=service,
                FormatVersion="aws_v1",
                Filters=[
                    {"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters.items()
                ],
                **({"NextToken": token} if token else {}),
            )
            products += page.get("PriceList", [])
            token = page.get("NextToken")
            if not token:
                return products

    def _cached(self, key: tuple[str, ...], read: Any) -> float | None:
        if key not in self._rates:
            try:
                self._rates[key] = read()
            except Exception:  # noqa: BLE001 - unpriced, never guessed
                self._rates[key] = None
        return self._rates[key]

    def storage_rate(self, kind: str, *, region: str | None = None) -> float | None:
        """USD per GB-month: ``bundle`` (S3 Standard) or ``image`` (ECR private storage)."""
        where = region or self._region
        if kind == "bundle":
            return self._cached(
                ("s3", where),
                lambda: first_tier_price(
                    self._products(
                        "AmazonS3",
                        {
                            "regionCode": where,
                            "volumeType": "Standard",
                            "storageClass": "General Purpose",
                        },
                    ),
                    unit="GB-Mo",
                ),
            )
        if kind == "image":
            return self._cached(
                ("ecr", where),
                lambda: first_tier_price(
                    [
                        p
                        for p in self._products("AmazonECR", {"regionCode": where})
                        if "TimedStorage-ByteHrs" in str(p) and "Archive" not in str(p)
                    ],
                    unit="GB-Mo",
                ),
            )
        raise ValueError(f"unknown storage kind {kind!r}")

    def transfer_rate(self, from_region: str, to_region: str) -> float | None:
        """USD per GB from one region to another; 0 within a region."""
        if from_region == to_region:
            return 0.0
        return self._cached(
            ("transfer", from_region, to_region),
            lambda: first_tier_price(
                self._products(
                    "AWSDataTransfer",
                    {
                        "fromRegionCode": from_region,
                        "toRegionCode": to_region,
                        "transferType": "InterRegion Outbound",
                    },
                ),
                unit="GB",
            ),
        )

    def _read(self, instance_type: str, region: str) -> float | None:
        from ..drivers.sagemaker_async.quota_cost import hourly_price  # noqa: PLC0415

        try:
            client = self._client or boto3.client("pricing", region_name="us-east-1")
            products: list[Any] = []
            token = None
            while True:
                page = client.get_products(
                    ServiceCode="AmazonSageMaker",
                    FormatVersion="aws_v1",
                    Filters=[
                        {"Type": "TERM_MATCH", "Field": "regionCode", "Value": region},
                        {"Type": "TERM_MATCH", "Field": "instanceName", "Value": instance_type},
                    ],
                    **({"NextToken": token} if token else {}),
                )
                products += page.get("PriceList", [])
                token = page.get("NextToken")
                if not token:
                    break
            return hourly_price(products)
        except Exception:  # noqa: BLE001 - unpriced, never guessed
            return None


class EcrImageSizes:
    """Compressed image size in home's image repository, by ``repo@sha256:...`` URI."""

    def __init__(self, client: Any = None) -> None:
        self._client = client
        self._sizes: dict[str, int | None] = {}

    def size_bytes(self, image_uri: str) -> int | None:
        if image_uri in self._sizes:
            return self._sizes[image_uri]
        size: int | None = None
        try:
            name, _, digest = image_uri.partition("@")
            repository = name.split("/", 1)[1]
            client = self._client or boto3.client("ecr")
            details = client.describe_images(
                repositoryName=repository, imageIds=[{"imageDigest": digest}]
            )["imageDetails"]
            size = int(details[0]["imageSizeInBytes"]) if details else None
        except Exception:  # noqa: BLE001 - unknown, never guessed
            size = None
        self._sizes[image_uri] = size
        return size
