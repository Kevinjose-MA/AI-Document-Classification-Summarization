"""
Move pre-multi-tenancy data into one organization.

Accounts and documents created before multi-tenancy have no org_id; they only see
each other. This script creates an organization and assigns every record without an
org_id (users, documents, audit entries, ingestion sources) to it.

Usage (from backend/, with MONGO_URI / DB_NAME set):
    python -m scripts.migrate_to_orgs --name "Hindusthan Institute of Technology"          # dry run
    python -m scripts.migrate_to_orgs --name "Hindusthan Institute of Technology" --apply

Dry run by default: it only prints what would change. Run it once; a second run finds
nothing left to move.
"""
import argparse


def _collections():
    from app.models.ingestion_source import IngestionSourceModel
    from app.models.models import AuditLogModel, DocumentModel, UserModel
    return {"users": UserModel, "documents": DocumentModel,
            "audit entries": AuditLogModel, "ingestion sources": IngestionSourceModel}


def migrate(name: str, apply: bool = False) -> dict:
    from app.models.models import OrganizationModel
    counts = {label: model.objects(org_id=None).count() for label, model in _collections().items()}
    if apply and any(counts.values()):
        org = OrganizationModel(name=name.strip()).save()
        for model in _collections().values():
            # raw update: skips per-document save hooks, which is what a bulk move needs
            model.objects(org_id=None).update(set__org_id=str(org.id))
        counts["organization_id"] = str(org.id)
    return counts


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Assign pre-multi-tenancy data to an organization.")
    parser.add_argument("--name", required=True, help="Name of the organization to create")
    parser.add_argument("--apply", action="store_true", help="Write the changes (default: dry run)")
    args = parser.parse_args(argv)

    from app.core.config import init_db
    init_db()

    counts = migrate(args.name, args.apply)
    for label, n in counts.items():
        print(f"{label}: {n}")
    print("Applied." if args.apply else "Dry run only; add --apply to write.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
