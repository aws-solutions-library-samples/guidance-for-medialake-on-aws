"""One definition of the Media Lake WAF rule set, shared by every WebACL.

An API request crosses TWO WebACLs: the CLOUDFRONT-scope ACL on the distribution
(``EdgeStack``) and the REGIONAL ACL on the API Gateway stage (``rest_api.py``). A
request is only allowed if it clears both, so an override that exists in one ACL but
not the other is not an override at all — the request is blocked at whichever layer
still enforces. The two rule lists used to be hand-copied (one as typed properties,
one as raw dicts) and had drifted: the regional ACL overrode ``SizeRestrictions_BODY``
to **Allow**, the CloudFront ACL to **Count**. Allow is a *terminating* action, so on
the regional ACL every body over 8 KB skipped KnownBadInputs and SQLi entirely.

Building both lists here keeps them identical by construction.
"""

from __future__ import annotations

from aws_cdk import aws_wafv2 as wafv2

#: Common Rule Set rules overridden to Count. Count keeps the match visible in
#: CloudWatch/WAF logs while letting evaluation CONTINUE to later rules — never use
#: Allow here, which terminates evaluation and skips every rule after it.
#:
#: * SizeRestrictions_BODY — the pipeline editor's PATCH /pipelines/{id} sends the
#:   full node graph, which exceeds 8 KB for any non-trivial pipeline.
#: * GenericRFI_BODY — node configs, connector definitions and template imports
#:   legitimately embed s3:// and https:// URIs, which this rule misreads as remote
#:   file inclusion.
#: * CrossSiteScripting_BODY — prompt bodies are arbitrary text and may describe
#:   HTML/markup (few-shot examples). Rendered output is protected by React escaping
#:   and the CSP response headers on the distribution.
COMMON_RULE_SET_COUNT_OVERRIDES: tuple[str, ...] = (
    "SizeRestrictions_BODY",
    "GenericRFI_BODY",
    "CrossSiteScripting_BODY",
)

#: Paths the CloudFront ACL excludes from the Common Rule Set (via a scope-down statement).
#:
#: OAuth is made of URLs in query strings: ``client_id`` is a Client ID Metadata Document
#: URL (``https://claude.ai/...``), ``redirect_uri`` is ``https://claude.ai/api/...`` or,
#: for a client on the user's machine, ``http://127.0.0.1:<port>/callback``. The Common
#: Rule Set reads those as remote file inclusion (GenericRFI_QUERYARGUMENTS) and metadata
#: SSRF (EC2MetaDataSSRF_*) and blocked every sign-in on the first dev deploy. The OAuth
#: front validates each of those values against a per-client allowlist, so the Common Rule
#: Set adds nothing on these two paths; KnownBadInputs and SQLi still apply to them, and
#: every other path keeps the full baseline. The regional API ACL is untouched: the OAuth
#: paths exist only behind CloudFront.
CLOUDFRONT_COMMON_RULE_SET_EXCLUDED_PATHS: tuple[str, ...] = ("/oauth/authorize", "/oauth/token")

#: SQLi body rules overridden to Count: Media Lake has no SQL data store (DynamoDB +
#: OpenSearch), so SQLi matches on free text (prompts, transcripts, descriptions) are
#: always false positives. Query-string, cookie and URI-path SQLi rules stay enforced.
SQLI_RULE_SET_COUNT_OVERRIDES: tuple[str, ...] = ("SQLi_BODY", "SQLiExtendedPatterns_BODY")


def _visibility(metric_name: str) -> wafv2.CfnWebACL.VisibilityConfigProperty:
    return wafv2.CfnWebACL.VisibilityConfigProperty(
        cloud_watch_metrics_enabled=True,
        metric_name=metric_name,
        sampled_requests_enabled=True,
    )


def web_acl_visibility(metric_name: str) -> wafv2.CfnWebACL.VisibilityConfigProperty:
    """Visibility config for the WebACL itself (metrics + sampled requests on)."""
    return _visibility(metric_name)


def _managed_group(
    name: str,
    priority: int,
    *,
    count_overrides: tuple[str, ...] = (),
    metric_suffix: str = "",
    excluded_paths: tuple[str, ...] = (),
) -> wafv2.CfnWebACL.RuleProperty:
    overrides = [
        wafv2.CfnWebACL.RuleActionOverrideProperty(
            name=rule, action_to_use=wafv2.CfnWebACL.RuleActionProperty(count={})
        )
        for rule in count_overrides
    ]
    scope_down = None
    if excluded_paths:
        # "Not one of these exact paths": the group is evaluated for every other request.
        matches = [
            wafv2.CfnWebACL.StatementProperty(
                byte_match_statement=wafv2.CfnWebACL.ByteMatchStatementProperty(
                    field_to_match=wafv2.CfnWebACL.FieldToMatchProperty(uri_path={}),
                    positional_constraint="EXACTLY",
                    search_string=path,
                    text_transformations=[
                        wafv2.CfnWebACL.TextTransformationProperty(priority=0, type="LOWERCASE")
                    ],
                )
            )
            for path in excluded_paths
        ]
        inner = (
            matches[0]
            if len(matches) == 1
            else wafv2.CfnWebACL.StatementProperty(
                or_statement=wafv2.CfnWebACL.OrStatementProperty(statements=matches)
            )
        )
        scope_down = wafv2.CfnWebACL.StatementProperty(
            not_statement=wafv2.CfnWebACL.NotStatementProperty(statement=inner)
        )
    return wafv2.CfnWebACL.RuleProperty(
        name=name,
        priority=priority,
        override_action=wafv2.CfnWebACL.OverrideActionProperty(none={}),
        statement=wafv2.CfnWebACL.StatementProperty(
            managed_rule_group_statement=wafv2.CfnWebACL.ManagedRuleGroupStatementProperty(
                vendor_name="AWS",
                name=name,
                rule_action_overrides=overrides or None,
                scope_down_statement=scope_down,
            )
        ),
        visibility_config=_visibility(f"{name}{metric_suffix}"),
    )


#: The Common Rule Set rule that blocks a request with no ``User-Agent`` header, and the
#: label it puts on such a request (AWS WAF developer guide, "Baseline rule groups").
NO_USER_AGENT_RULE = "NoUserAgent_HEADER"
NO_USER_AGENT_LABEL = "awswaf:managed:aws:core-rule-set:NoUserAgent_Header"


def managed_baseline_rules(
    *,
    metric_suffix: str = "",
    common_excluded_paths: tuple[str, ...] = (),
    common_extra_count_overrides: tuple[str, ...] = (),
) -> list[wafv2.CfnWebACL.RuleProperty]:
    """The AWS managed baseline shared by every Media Lake WebACL (priorities 1-3).

    Args:
        metric_suffix: Appended to each rule's CloudWatch metric name. The regional
            ACL historically published ``<Rule>Metric`` and the CloudFront ACL
            ``<Rule>``; the suffix keeps both metric series (and anything graphing
            them) unchanged.
        common_excluded_paths: Exact paths the Common Rule Set is not evaluated for. The
            CloudFront ACL passes :data:`CLOUDFRONT_COMMON_RULE_SET_EXCLUDED_PATHS`.
        common_extra_count_overrides: Common Rule Set rules this one ACL also overrides to
            Count, because a rule of its own decides them (:func:`no_user_agent_rule`).
    """
    return [
        _managed_group(
            "AWSManagedRulesCommonRuleSet",
            1,
            count_overrides=(*COMMON_RULE_SET_COUNT_OVERRIDES, *common_extra_count_overrides),
            metric_suffix=metric_suffix,
            excluded_paths=common_excluded_paths,
        ),
        _managed_group("AWSManagedRulesKnownBadInputsRuleSet", 2, metric_suffix=metric_suffix),
        _managed_group(
            "AWSManagedRulesSQLiRuleSet",
            3,
            count_overrides=SQLI_RULE_SET_COUNT_OVERRIDES,
            metric_suffix=metric_suffix,
        ),
    ]


def no_user_agent_rule(
    name: str, priority: int, *, unless_header: str
) -> wafv2.CfnWebACL.RuleProperty:
    """Block a request with no ``User-Agent`` header, unless it carries ``unless_header``.

    The ACL that uses this overrides the Common Rule Set's own
    :data:`NO_USER_AGENT_RULE` to Count (``common_extra_count_overrides``), which leaves
    its label on the request, and this rule blocks every labelled request but the one
    sender known to send no ``User-Agent``. ``priority`` must be higher than the Common
    Rule Set's: a label is seen only by the rules that run after the one that set it.

    The header only tells senders apart; it proves nothing, and neither did the rule it
    narrows (any caller can send a ``User-Agent``). The endpoint behind the ACL still
    verifies every request.
    """
    return wafv2.CfnWebACL.RuleProperty(
        name=name,
        priority=priority,
        action=wafv2.CfnWebACL.RuleActionProperty(block={}),
        statement=wafv2.CfnWebACL.StatementProperty(
            and_statement=wafv2.CfnWebACL.AndStatementProperty(
                statements=[
                    wafv2.CfnWebACL.StatementProperty(
                        label_match_statement=wafv2.CfnWebACL.LabelMatchStatementProperty(
                            scope="LABEL", key=NO_USER_AGENT_LABEL
                        )
                    ),
                    wafv2.CfnWebACL.StatementProperty(
                        not_statement=wafv2.CfnWebACL.NotStatementProperty(
                            statement=wafv2.CfnWebACL.StatementProperty(
                                size_constraint_statement=wafv2.CfnWebACL.SizeConstraintStatementProperty(
                                    field_to_match=wafv2.CfnWebACL.FieldToMatchProperty(
                                        single_header={"Name": unless_header}
                                    ),
                                    comparison_operator="GT",
                                    size=0,
                                    text_transformations=[
                                        wafv2.CfnWebACL.TextTransformationProperty(
                                            priority=0, type="NONE"
                                        )
                                    ],
                                )
                            )
                        )
                    ),
                ]
            )
        ),
        visibility_config=_visibility(name),
    )


def ip_reputation_rule(priority: int) -> wafv2.CfnWebACL.RuleProperty:
    """AWS managed IP reputation list (known botnets, scanners). Near-zero false positives."""
    return _managed_group("AWSManagedRulesAmazonIpReputationList", priority)


def rate_limit_rule(
    name: str,
    priority: int,
    limit: int,
    *,
    path_prefix: str | None = None,
    block_response: wafv2.CfnWebACL.CustomResponseProperty | None = None,
) -> wafv2.CfnWebACL.RuleProperty:
    """Block a source IP that exceeds ``limit`` requests per 5 minutes.

    Args:
        name: Rule and metric name.
        priority: Evaluation priority.
        limit: Requests per 5-minute window per source IP (WAF minimum is 10).
        path_prefix: When set, only requests whose URI path starts with this prefix
            count towards (and are blocked by) the limit.
        block_response: Custom status/body for a blocked request (default 403).
    """
    scope_down = None
    if path_prefix:
        scope_down = wafv2.CfnWebACL.StatementProperty(
            byte_match_statement=wafv2.CfnWebACL.ByteMatchStatementProperty(
                field_to_match=wafv2.CfnWebACL.FieldToMatchProperty(uri_path={}),
                positional_constraint="STARTS_WITH",
                search_string=path_prefix,
                text_transformations=[
                    wafv2.CfnWebACL.TextTransformationProperty(priority=0, type="LOWERCASE")
                ],
            )
        )
    return _ip_rate_rule(name, priority, limit, scope_down, block_response)


def _ip_rate_rule(
    name: str,
    priority: int,
    limit: int,
    scope_down: wafv2.CfnWebACL.StatementProperty | None,
    block_response: wafv2.CfnWebACL.CustomResponseProperty | None,
) -> wafv2.CfnWebACL.RuleProperty:
    block = (
        wafv2.CfnWebACL.BlockActionProperty(custom_response=block_response)
        if block_response
        else {}
    )
    return wafv2.CfnWebACL.RuleProperty(
        name=name,
        priority=priority,
        action=wafv2.CfnWebACL.RuleActionProperty(block=block),
        statement=wafv2.CfnWebACL.StatementProperty(
            rate_based_statement=wafv2.CfnWebACL.RateBasedStatementProperty(
                limit=limit,
                aggregate_key_type="IP",
                scope_down_statement=scope_down,
            )
        ),
        visibility_config=_visibility(name),
    )


#: Key of the WebACL custom response body used by Cognito throttle blocks.
COGNITO_THROTTLE_BODY_KEY = "CognitoTooManyRequests"


def cognito_throttle_response_bodies() -> dict[str, wafv2.CfnWebACL.CustomResponseBodyProperty]:
    """WebACL ``custom_response_bodies`` for :func:`cognito_throttle_response`.

    The body has the user-pools API's own error shape, so the browser SDK reads it as
    ``TooManyRequestsException`` and the app shows "too many attempts". The user-pools
    API passes a custom block status through only in the 400-499 range.
    """
    return {
        COGNITO_THROTTLE_BODY_KEY: wafv2.CfnWebACL.CustomResponseBodyProperty(
            content_type="APPLICATION_JSON",
            content='{"__type":"TooManyRequestsException","message":"Too many requests."}',
        )
    }


def cognito_throttle_response() -> wafv2.CfnWebACL.CustomResponseProperty:
    """A 429 block response carrying the Cognito-shaped throttle body."""
    return wafv2.CfnWebACL.CustomResponseProperty(
        response_code=429,
        custom_response_body_key=COGNITO_THROTTLE_BODY_KEY,
        response_headers=[
            wafv2.CfnWebACL.CustomHTTPHeaderProperty(
                name="x-amzn-ErrorType", value="TooManyRequestsException"
            )
        ],
    )


def throttle_response() -> wafv2.CfnWebACL.CustomResponseProperty:
    """A plain 429 block response, for rate limits on API routes."""
    return wafv2.CfnWebACL.CustomResponseProperty(response_code=429)


def mcp_vendor_allow_rule(
    name: str,
    priority: int,
    ip_set_arn: str,
    path_prefixes: tuple[str, ...] = ("/mcp", "/oauth/", "/.well-known/oauth-"),
) -> wafv2.CfnWebACL.RuleProperty:
    """Allow MCP and OAuth requests from hosted MCP clients' egress ranges, before rate limiting.

    One vendor egress IP (claude.ai, Amazon Quick) carries many users, so the per-IP rate
    rule would count all of them as one source. This rule terminates evaluation with ALLOW
    for requests from the configured ranges on the MCP and OAuth paths only; it must have a
    lower priority number than the rate rule to run first.
    """
    path_statements = [
        wafv2.CfnWebACL.StatementProperty(
            byte_match_statement=wafv2.CfnWebACL.ByteMatchStatementProperty(
                field_to_match=wafv2.CfnWebACL.FieldToMatchProperty(uri_path={}),
                positional_constraint="STARTS_WITH",
                search_string=prefix,
                text_transformations=[
                    wafv2.CfnWebACL.TextTransformationProperty(priority=0, type="LOWERCASE")
                ],
            )
        )
        for prefix in path_prefixes
    ]
    return wafv2.CfnWebACL.RuleProperty(
        name=name,
        priority=priority,
        action=wafv2.CfnWebACL.RuleActionProperty(allow={}),
        statement=wafv2.CfnWebACL.StatementProperty(
            and_statement=wafv2.CfnWebACL.AndStatementProperty(
                statements=[
                    wafv2.CfnWebACL.StatementProperty(
                        ip_set_reference_statement=wafv2.CfnWebACL.IPSetReferenceStatementProperty(
                            arn=ip_set_arn
                        )
                    ),
                    wafv2.CfnWebACL.StatementProperty(
                        or_statement=wafv2.CfnWebACL.OrStatementProperty(statements=path_statements)
                    ),
                ]
            )
        ),
        visibility_config=_visibility(name),
    )
