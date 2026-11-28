"""Command Line Interface for Skynet Recovery Agent."""

import argparse
import sys
from pathlib import Path

from app.db.seed import reset_database, seed_database
from app.db.session import engine


def main():
    parser = argparse.ArgumentParser(description="Skynet Agent Service CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Reset command
    subparsers.add_parser("reset", help="Drop all tables and recreate empty database schema")

    # Seed command
    seed_parser = subparsers.add_parser("seed", help="Seed database with candidate kit fixtures")
    seed_parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("candidate_kit/data"),
        help="Path to candidate kit data directory",
    )

    args = parser.parse_args()

    if args.command == "reset":
        reset_database(engine)
        print("Database reset successfully (schema recreated).")

    elif args.command == "seed":
        counts = seed_database(engine, data_dir=args.data_dir)
        print("Database seeded successfully:")
        for k, v in counts.items():
            print(f"  - {k}: {v}")


if __name__ == "__main__":
    main()
