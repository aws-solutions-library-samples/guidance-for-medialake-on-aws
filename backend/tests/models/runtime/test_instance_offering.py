"""``ServiceQuotaOffering``: an endpoint quota listed in the region means the type is offered."""

from __future__ import annotations

from models.runtime.infra.instance_offering import ServiceQuotaOffering


class FakeQuotas:
    def __init__(self, pages: list[list[str]], fail: bool = False) -> None:
        self.pages, self.fail, self.calls = pages, fail, 0
        self.max_results: list[int | None] = []

    def list_service_quotas(
        self, ServiceCode: str, NextToken: str | None = None, MaxResults: int | None = None
    ) -> dict:
        assert ServiceCode == "sagemaker"
        self.calls += 1
        self.max_results.append(MaxResults)
        if self.fail:
            raise RuntimeError("AccessDenied")
        i = int(NextToken or 0)
        page = {"Quotas": [{"QuotaName": n} for n in self.pages[i]]}
        if i + 1 < len(self.pages):
            page["NextToken"] = str(i + 1)
        return page


def test_listed_quotas_across_pages_are_offered_and_others_are_not() -> None:
    client = FakeQuotas(
        [["ml.g6.xlarge for endpoint usage"], ["ml.g6.2xlarge for endpoint usage", "other"]]
    )
    o = ServiceQuotaOffering(client)
    assert o.offered(["ml.g6.2xlarge", "ml.g6e.xlarge"]) == {
        "ml.g6.2xlarge": True,
        "ml.g6e.xlarge": False,
    }
    o.offered(["ml.g6.xlarge"])
    assert client.calls == 2  # read once, then cached


def test_every_quota_page_is_requested_at_the_api_maximum_of_100() -> None:
    client = FakeQuotas([["a"], ["b"], ["ml.g6.xlarge for endpoint usage"]])
    o = ServiceQuotaOffering(client)
    assert o.offered(["ml.g6.xlarge"]) == {"ml.g6.xlarge": True}
    assert client.max_results == [100, 100, 100]  # first page and every NextToken page
    o.offered(["ml.g6e.xlarge"])
    o.offered(["ml.g6.xlarge"])
    assert client.calls == 3  # cached per container: no further calls


def test_an_unreadable_quota_list_is_unknown_never_a_refusal() -> None:
    o = ServiceQuotaOffering(FakeQuotas([], fail=True))
    assert o.offered(["ml.g6e.xlarge"]) == {"ml.g6e.xlarge": None}


# ---------------------------------------------------------------------------
# Storage and transfer prices, from Price List entries recorded on 2026-11-17
# ---------------------------------------------------------------------------

import json as _json  # noqa: E402

from models.runtime.infra.instance_offering import (  # noqa: E402
    EcrImageSizes,
    PriceListPricing,
    first_tier_price,
)


def _product(usage: str, dims: list[tuple[str, str, float]]) -> str:
    return _json.dumps(
        {
            "product": {"attributes": {"usagetype": usage}},
            "terms": {
                "OnDemand": {
                    "t": {
                        "priceDimensions": {
                            str(i): {"unit": u, "beginRange": b, "pricePerUnit": {"USD": str(p)}}
                            for i, (u, b, p) in enumerate(dims)
                        }
                    }
                }
            },
        }
    )


S3_EUC1 = _product(
    "EUC1-TimedStorage-ByteHrs",
    [("GB-Mo", "512000", 0.0225), ("GB-Mo", "51200", 0.0235), ("GB-Mo", "0", 0.0245)],
)
ECR_EUC1 = [
    _product("EUC1-TimedStorage-ByteHrs", [("GB-Mo", "0", 0.10)]),
    _product("EUC1-TimedStorage-Archive-ByteHrs", [("GB-Mo", "0", 0.04)]),
    _product("EUC1-Retrieval-Archive", [("GB", "0", 0.03)]),
]
EUW1_TO_EUC1 = _product("EU-EUC1-AWS-Out-Bytes", [("GB", "0", 0.02)])


class _PriceList:
    def __init__(self, by_service: dict[str, list[str]]) -> None:
        self.by_service = by_service
        self.calls: list[dict] = []

    def get_products(self, **kw):  # noqa: ANN003, ANN201
        self.calls.append(kw)
        return {"PriceList": self.by_service.get(kw["ServiceCode"], [])}


def test_the_first_tier_is_the_rate_under_50_tb() -> None:
    assert first_tier_price([S3_EUC1], unit="GB-Mo") == 0.0245


def test_storage_and_transfer_rates_come_from_the_price_list() -> None:
    pl = _PriceList(
        {"AmazonS3": [S3_EUC1], "AmazonECR": ECR_EUC1, "AWSDataTransfer": [EUW1_TO_EUC1]}
    )
    pricing = PriceListPricing("eu-west-1", client=pl)
    assert pricing.storage_rate("bundle", region="eu-central-1") == 0.0245
    assert pricing.storage_rate("image", region="eu-central-1") == 0.10  # not the archive tier
    assert pricing.transfer_rate("eu-west-1", "eu-central-1") == 0.02
    assert pricing.transfer_rate("eu-west-1", "eu-west-1") == 0.0  # no call: same region
    n = len(pl.calls)
    pricing.storage_rate("bundle", region="eu-central-1")
    assert len(pl.calls) == n  # cached
    transfer = next(c for c in pl.calls if c["ServiceCode"] == "AWSDataTransfer")
    assert {"Type": "TERM_MATCH", "Field": "transferType", "Value": "InterRegion Outbound"} in (
        transfer["Filters"]
    )


def test_an_unreadable_price_is_unpriced() -> None:
    class Broken:
        def get_products(self, **_kw):  # noqa: ANN003, ANN202
            raise RuntimeError("throttled")

    pricing = PriceListPricing("eu-west-1", client=Broken())
    assert pricing.storage_rate("bundle") is None
    assert pricing.transfer_rate("eu-west-1", "us-east-1") is None


def test_image_sizes_are_read_by_digest_and_cached() -> None:
    class Ecr:
        calls = 0

        def describe_images(self, **kw):  # noqa: ANN003, ANN201
            Ecr.calls += 1
            assert kw["repositoryName"] == "m2-dev-modelctl-images"
            return {"imageDetails": [{"imageSizeInBytes": 1_500_000_000}]}

    sizes = EcrImageSizes(client=Ecr())
    uri = "123456789012.dkr.ecr.eu-west-1.amazonaws.com/m2-dev-modelctl-images@sha256:" + "a" * 64
    assert sizes.size_bytes(uri) == 1_500_000_000
    assert sizes.size_bytes(uri) == 1_500_000_000 and Ecr.calls == 1
    assert EcrImageSizes(client=object()).size_bytes(uri) is None


# ---------------------------------------------------------------------------
# Endpoint quota headroom
# ---------------------------------------------------------------------------


class _Quotas:
    def __init__(self, values: dict[str, int]) -> None:
        self.values = values

    def list_service_quotas(self, **kw: object) -> dict:
        return {
            "Quotas": [
                {"QuotaName": f"{t} for endpoint usage", "Value": float(v)}
                for t, v in self.values.items()
            ]
        }


class _SageMaker:
    """Endpoints by status: ``{name: (status, config, {variant: counts})}``."""

    def __init__(self, endpoints: dict, configs: dict) -> None:
        self.endpoints, self.configs = endpoints, configs

    def list_endpoints(self, StatusEquals: str, **kw: object) -> dict:
        return {
            "Endpoints": [
                {"EndpointName": n}
                for n, (st, _c, _v) in self.endpoints.items()
                if st == StatusEquals
            ]
        }

    def describe_endpoint(self, EndpointName: str) -> dict:
        _st, cfg, variants = self.endpoints[EndpointName]
        return {"EndpointConfigName": cfg, "ProductionVariants": variants}

    def describe_endpoint_config(self, EndpointConfigName: str) -> dict:
        return {"ProductionVariants": self.configs[EndpointConfigName]}


def test_headroom_is_the_quota_minus_what_live_endpoints_hold() -> None:
    sagemaker = _SageMaker(
        {
            "single": (
                "InService",
                "c1",
                [{"VariantName": "v", "CurrentInstanceCount": 1, "DesiredInstanceCount": 1}],
            ),
            "pooled-running": (
                "InService",
                "c2",
                [
                    {
                        "VariantName": "v",
                        "CurrentInstanceCount": 1,
                        "DesiredInstanceCount": 1,
                        "InstancePools": [
                            {"InstanceType": "ml.b", "CurrentInstanceCount": 0},
                            {"InstanceType": "ml.c", "CurrentInstanceCount": 1},
                        ],
                    }
                ],
            ),
            "pooled-starting": (
                "Creating",
                "c3",
                [{"VariantName": "v", "CurrentInstanceCount": 0, "DesiredInstanceCount": 1}],
            ),
            "gone": ("Failed", "c1", []),
        },
        {
            "c1": [{"VariantName": "v", "InstanceType": "ml.a"}],
            "c2": [{"VariantName": "v"}],
            "c3": [
                {
                    "VariantName": "v",
                    "InstancePools": [
                        {"InstanceType": "ml.b", "Priority": 1},
                        {"InstanceType": "ml.c", "Priority": 2},
                    ],
                }
            ],
        },
    )
    o = ServiceQuotaOffering(_Quotas({"ml.a": 1, "ml.b": 2, "ml.c": 1, "ml.d": 1}), sagemaker)
    assert o.headroom(["ml.a", "ml.b", "ml.c", "ml.d", "ml.unlisted"]) == {
        "ml.a": 0,  # held by the single-type endpoint
        "ml.b": 1,  # the starting pool charges its first type
        "ml.c": 0,  # the running pool holds one
        "ml.d": 1,
        "ml.unlisted": None,
    }


def test_headroom_is_unknown_when_usage_cannot_be_read() -> None:
    class Broken(_SageMaker):
        def list_endpoints(self, **kw: object) -> dict:
            raise RuntimeError("AccessDenied")

    o = ServiceQuotaOffering(_Quotas({"ml.a": 1}), Broken({}, {}))
    assert o.headroom(["ml.a"]) == {"ml.a": None}
