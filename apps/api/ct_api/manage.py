"""Operator commands.

    python -m ct_api.manage create-org --name "Acme" [--plan free]
    python -m ct_api.manage create-key --org <org-id> [--name ci]
"""

from __future__ import annotations

import argparse
import re
import sys
import uuid

from . import dal
from .db import get_sessionmaker
from .models import Org
from .plans import PLANS


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return f"{s or 'org'}-{uuid.uuid4().hex[:6]}"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ct_api.manage")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("create-org", help="create an org and print an API key for it")
    o.add_argument("--name", required=True)
    o.add_argument("--plan", default="free", choices=list(PLANS))
    k = sub.add_parser("create-key", help="mint an API key for an existing org")
    k.add_argument("--org", required=True, type=uuid.UUID)
    k.add_argument("--name", default="cli")
    args = p.parse_args(argv)

    db = get_sessionmaker()()
    try:
        if args.cmd == "create-org":
            org = Org(name=args.name, slug=_slug(args.name), plan=args.plan)
            db.add(org)
            db.flush()
            _, key = dal.create_api_key(org.id, db, "bootstrap")
            db.commit()
            print(f"org_id={org.id}")
            print(f"api_key={key}")
        elif args.cmd == "create-key":
            _, key = dal.create_api_key(args.org, db, args.name)
            db.commit()
            print(f"api_key={key}")
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
