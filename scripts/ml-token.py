#!/usr/bin/env python3
"""Mint a Media Lake API access token, and print an API base URL to use it against.

WHY THIS EXISTS

Every read against the deployed API needs a Cognito token, and the details that
make one work are easy to get wrong and expensive to rediscover:

* The **username is the account's email address**, not its login name.
* The API authorizer wants the **AccessToken**, not the IdToken. Sending the
  IdToken fails as an ordinary 401, which looks like a wrong password.
* The user pool and app client ids are per-deployment and live in SSM, so
  hardcoding them silently targets the wrong environment after a redeploy.

The token also lasts an hour, so this gets run repeatedly. Keeping it in the repo
rather than in ``/tmp`` matters: ``/tmp`` is periodically cleaned by macOS, which
has already taken the previous copy of this knowledge with it.

THE PASSWORD IS NEVER STORED OR PRINTED

It is read from ``ML_PASSWORD`` and used once. The token is written to
``--out`` with mode 600 and is the only thing persisted.

    export ML_PASSWORD=...
    python scripts/ml-token.py --email you@example.com
    curl -H "Authorization: Bearer $(cat .ml-token)" "$(python scripts/ml-token.py --print-api)/entities"
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

import boto3

DEFAULT_OUT = Path(__file__).resolve().parent.parent / ".ml-token"


def _ssm(session, name: str) -> str:
    return session.client("ssm").get_parameter(Name=name)["Parameter"]["Value"].strip()


def api_base(session, prefix: str, environment: str) -> str:
    """The CloudFront API base, which is what the browser and the UI both use.

    Preferred over the raw API Gateway endpoint because it is the path the
    deployed frontend takes, so a check here exercises what users exercise.
    """
    return _ssm(session, f"/{prefix}/{environment}/cloudfront-api-url")


def mint(session, prefix: str, environment: str, email: str, password: str) -> str:
    client_id = _ssm(session, f"/{prefix}/{environment}/auth/user-pool-client-id")
    idp = session.client("cognito-idp")
    try:
        response = idp.initiate_auth(
            ClientId=client_id,
            AuthFlow="USER_PASSWORD_AUTH",
            AuthParameters={"USERNAME": email, "PASSWORD": password},
        )
    except idp.exceptions.NotAuthorizedException as exc:
        raise SystemExit(
            f"Cognito refused the credentials for {email!r}. The username is the "
            "account's EMAIL, not its login name — check that first."
        ) from exc
    if "AuthenticationResult" not in response:
        raise SystemExit(
            "Cognito answered with a challenge rather than tokens: "
            f"{response.get('ChallengeName')}. Complete it in the UI once, then retry."
        )
    # AccessToken, deliberately: the API authorizer rejects the IdToken with a
    # plain 401, which is indistinguishable from a bad password.
    return response["AuthenticationResult"]["AccessToken"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--email",
        default=os.environ.get("ML_EMAIL"),
        help="account email to sign in as (default: $ML_EMAIL)",
    )
    ap.add_argument("--prefix", default="ml2")
    ap.add_argument("--environment", default="dev")
    ap.add_argument("--profile", default=None)
    ap.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or "us-east-1",
    )
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument(
        "--print-api",
        action="store_true",
        help="print the API base URL and exit; mints nothing",
    )
    args = ap.parse_args()

    session = boto3.Session(profile_name=args.profile, region_name=args.region)

    if args.print_api:
        print(api_base(session, args.prefix, args.environment))
        return 0

    if not args.email:
        raise SystemExit("pass --email or set ML_EMAIL to the account's email address.")

    password = os.environ.get("ML_PASSWORD")
    if not password:
        raise SystemExit(
            "set ML_PASSWORD in the environment. It is used once and never stored."
        )

    token = mint(session, args.prefix, args.environment, args.email, password)
    args.out.write_text(token)
    args.out.chmod(stat.S_IRUSR | stat.S_IWUSR)
    print(f"token written to {args.out} (mode 600), valid ~1h")
    print(f"api base: {api_base(session, args.prefix, args.environment)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
