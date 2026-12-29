"""
Controlled bootstrap of the FIRST platform administrator.

Public sign-up creates a NEW organization (the registrant is its admin). This script
creates an admin WITHOUT an organization, for deployments that predate multi-tenancy;
such an admin sees only pre-migration data (see scripts/migrate_to_orgs.py).

Usage (run from the backend/ directory, with MONGO_URI / DB_NAME set):
    python -m scripts.create_admin --email admin@example.org --name "Platform Admin"
    python -m scripts.create_admin --email existing@example.org --promote-existing

The password is read interactively (or from ADMIN_PASSWORD for automation).
It is never accepted as a command-line argument, so it does not land in shell history.

Safety rules:
  * Refuses to run if any active admin already exists. Further admins are
    created through the admin UI / API by an existing admin.
  * Promoting an existing account requires --promote-existing explicitly.
"""
import argparse
import getpass
import os
import sys

MIN_PASSWORD_LENGTH = 12


class BootstrapError(Exception):
    pass


def bootstrap_admin(email: str, name: str | None, password: str | None,
                    promote_existing: bool = False):
    """Create or promote the first admin. Returns (user, action)."""
    from app.models.models import UserModel
    from app.api.auth import hash_password

    email = (email or "").strip().lower()
    if not email or "@" not in email:
        raise BootstrapError("A valid --email is required.")

    if UserModel.objects(role="admin", is_active=True).count() > 0:
        raise BootstrapError(
            "An active admin already exists. Create further admins from the admin "
            "console; this script only bootstraps the first one.")

    existing = UserModel.objects(email=email).first()
    if existing:
        if not promote_existing:
            raise BootstrapError(
                f"An account for {email} already exists. Re-run with --promote-existing "
                "to make it the first admin.")
        existing.role = "admin"
        existing.is_active = True
        existing.save()
        return existing, "promoted"

    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise BootstrapError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")

    username = email.split("@")[0]
    base, n = username, 1
    while UserModel.objects(username=username).first():
        username = f"{base}{n}"
        n += 1

    user = UserModel(
        email=email,
        password=hash_password(password),
        name=(name or "Administrator").strip(),
        username=username,
        role="admin",
        is_active=True,
    ).save()
    return user, "created"


def _read_password() -> str:
    env_pw = os.getenv("ADMIN_PASSWORD")
    if env_pw:
        return env_pw
    pw1 = getpass.getpass("New admin password: ")
    pw2 = getpass.getpass("Repeat password: ")
    if pw1 != pw2:
        raise BootstrapError("Passwords do not match.")
    return pw1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap the first platform admin.")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", default=None)
    parser.add_argument("--promote-existing", action="store_true",
                        help="Promote an existing account with this email instead of creating one.")
    args = parser.parse_args(argv)

    from app.core.config import init_db
    init_db()

    try:
        password = None if args.promote_existing else _read_password()
        user, action = bootstrap_admin(args.email, args.name, password, args.promote_existing)
    except BootstrapError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    print(f"Admin {action}: {user.email}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
