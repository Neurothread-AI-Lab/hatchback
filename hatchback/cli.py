import argparse
import sys
from .commands.init import handle_init
from .commands.run import handle_run
from .commands.migrate import handle_migrate
from .commands.make import handle_make
from .commands.remove import handle_remove
from .commands.add import handle_add
from .commands.upgrade import handle_upgrade
from .commands.migrate_post_quantum import handle_migrate_post_quantum
from .commands.seed import handle_seed
from .commands.test import handle_test
from .commands.inspect import handle_inspect
from .utils import console, play_intro
from . import __version__

def main():
    parser = argparse.ArgumentParser(
        description="Hatchback CLI - A production-ready FastAPI boilerplate generator and manager.",
        formatter_class=argparse.RawTextHelpFormatter,
        epilog="""
Examples (tip: 'hbk' is a shortcut for 'hatchback'):
  # Initialize a new project
  hbk init my_awesome_project

  # Run the development server
  hbk run --host 0.0.0.0 --port 8000

  # Create a new migration
  hbk migrate create -m "create users table"

  # Apply migrations
  hbk migrate apply

  # Rollback the last migration
  hbk migrate downgrade

  # Rollback multiple steps
  hbk migrate downgrade -r -2

  # Scaffold a new resource (Model, Service, Repository, etc.)
  hbk make product

  # Remove a scaffolded resource and clean up imports
  hbk remove product

  # Seed the database with default tenant and admin user
  hbk seed

  # Inspect an existing database and generate models
  hbk inspect --url postgresql://user:pass@localhost/db --output app/models/legacy.py

  # Upgrade skills and infrastructure in an existing project
  hbk upgrade

  # Migrate a pre-0.4.0 project to post-quantum hybrid auth (dry-run first)
  hbk migrate-post-quantum --dry-run
  hbk migrate-post-quantum --phase b --key-format files

  # Run tests
  hbk test
"""
    )
    
    parser.add_argument("--version", action="version", version=f"Hatchback CLI v{__version__}")
    
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    init_parser = subparsers.add_parser(
        "init", 
        help="Initialize a new project with Docker, Alembic, and best practices",
        description="Bootstrap a new FastAPI project. Sets up directory structure, virtual environment, and configuration."
    )
    init_parser.add_argument("project_name", nargs="?", help="Project name")
    init_parser.add_argument("--install", action="store_true", help="Install dependencies")
    init_parser.add_argument("--no-install", action="store_true", help="Skip installation")
    init_parser.add_argument("--use-uv", action="store_true", help="Use uv for faster installation")
    init_parser.add_argument("--docker", action="store_true", help="Include Docker")
    init_parser.add_argument("--no-docker", action="store_true", help="Skip Docker")
    init_parser.add_argument("--stripe", action="store_true", help="Include Stripe payment integration")
    init_parser.add_argument("--no-stripe", action="store_true", help="Skip Stripe payment integration")

    run_parser = subparsers.add_parser(
        "run", 
        help="Run the development server with hot-reload",
        description="Start the Uvicorn server with hot-reload enabled. Useful for development."
    )
    run_parser.add_argument("--port", type=int, default=8000, help="Port to run on")
    run_parser.add_argument("--host", default="127.0.0.1", help="Host to run on")

    migrate_parser = subparsers.add_parser(
        "migrate", 
        help="Manage database migrations (create/apply/downgrade)",
        description="Wrapper around Alembic to easily create, apply, and rollback database migrations."
    )
    migrate_parser.add_argument("action", choices=["create", "apply", "downgrade"], help="Action: create, apply, or downgrade")
    migrate_parser.add_argument("-r", "--revision", default="-1", help="Revision target for downgrade (default: -1, i.e. one step back)")
    migrate_parser.add_argument("-m", "--message", help="Migration message (required for create)")

    make_parser = subparsers.add_parser(
        "make", 
        help="Scaffold a new resource (Model, Service, Repository, etc.)",
        description="Generate a new resource. Creates Model, Schema, Repository, Service, and Controller files automatically."
    )
    make_parser.add_argument("resource", help="Name of the resource (snake_case)")

    remove_parser = subparsers.add_parser(
        "remove",
        help="Remove a scaffolded resource or uninstall an optional module",
        description="Remove a previously scaffolded resource OR uninstall an optional module (stripe, docker, ...). The command auto-detects which one based on the name."
    )
    remove_parser.add_argument("resource", help="Name of the resource or module to remove")
    remove_parser.add_argument("--force", "-f", action="store_true", help="Skip confirmation prompt")

    add_parser = subparsers.add_parser(
        "add",
        help="Install an optional module (stripe, docker, ...) into the current project",
        description="Install a Hatchback optional module from optional_templates into the current project. Use 'hbk add --list' to see what's available."
    )
    add_parser.add_argument("module", nargs="?", help="Module name to install (e.g. stripe, docker)")
    add_parser.add_argument("--list", action="store_true", help="List available modules and exit")

    seed_parser = subparsers.add_parser(
        "seed", 
        help="Seed the database with default tenant and admin user",
        description="Run the seed.py script to populate the database with initial data."
    )
    seed_parser.add_argument("--password", help="Admin password (optional, will prompt if not provided)")

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="Inspect an existing database and generate SQLAlchemy models",
        description="Reflects tables from a database URL and generates SQLAlchemy model code using sqlacodegen."
    )
    inspect_parser.add_argument("--url", help="Database connection URL")
    inspect_parser.add_argument("--output", help="Output file path (default: app/models/imported.py)")
    inspect_parser.add_argument("--scaffold", action="store_true", help="Automatically scaffold full architecture (Service, Repo, etc.) for each table")

    upgrade_parser = subparsers.add_parser(
        "upgrade",
        help="Sync latest skills and infrastructure files into this project",
        description="Update an existing project with the latest agent skills and infrastructure files from the installed version of Hatchback. Does not touch Docker files, user code, or config."
    )

    migrate_pq_parser = subparsers.add_parser(
        "migrate-post-quantum",
        help="Migrate a pre-0.4.0 project to post-quantum hybrid auth & security fixes",
        description=(
            "Automate migrating an existing pre-0.4.0 Hatchback project to "
            "hybrid EdDSA+ML-DSA-65 post-quantum auth and PR #4 security hardening. "
            "Safely backs up modified files and writes *.hatchback-new for customized code."
        ),
    )
    migrate_pq_parser.add_argument(
        "--project-dir",
        default=None,
        help="Path to the Hatchback project root (default: current directory)",
    )
    migrate_pq_parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Non-interactive mode (accept defaults: Phase B, --key-format files)",
    )
    migrate_pq_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview all actions without modifying files, backups, git, or keys",
    )
    migrate_pq_parser.add_argument(
        "--phase",
        choices=["a", "b", "A", "B"],
        default=None,
        help="Rollout phase: 'a' (HS256 legacy compat) or 'b' (EdDSA+ML-DSA-65 cutover)",
    )
    migrate_pq_parser.add_argument(
        "--key-format",
        choices=["files", "env"],
        default=None,
        help="Post-quantum key output format for Phase B: 'files' (keys/*.json) or 'env' (.env.pq.generated)",
    )
    migrate_pq_parser.add_argument(
        "--skip-git",
        action="store_true",
        help="Skip creating git tag/branch backup",
    )
    migrate_pq_parser.add_argument(
        "--skip-pip-upgrade",
        action="store_true",
        help="Skip prompting to run 'pip install --upgrade hatchback'",
    )
    migrate_pq_parser.add_argument(
        "--skip-install",
        action="store_true",
        help="Skip uninstalling python-jose and reinstalling requirements",
    )
    migrate_pq_parser.add_argument(
        "--skip-tests",
        action="store_true",
        help="Skip running 'APP_ENV=test pytest -q' after merging tests",
    )
    migrate_pq_parser.add_argument(
        "--skip-verify",
        action="store_true",
        help="Skip production fail-fast startup verification",
    )

    test_parser = subparsers.add_parser(
        "test", 
        help="Run tests using pytest",
        description="Run the test suite."
    )

    args = parser.parse_args()
    if args.command == "init": handle_init(args)
    elif args.command == "run": handle_run(args)
    elif args.command == "migrate": handle_migrate(args)
    elif args.command == "make": handle_make(args)
    elif args.command == "remove": handle_remove(args)
    elif args.command == "add": handle_add(args)
    elif args.command == "seed": handle_seed(args)
    elif args.command == "inspect": handle_inspect(args)
    elif args.command == "upgrade": handle_upgrade(args)
    elif args.command == "migrate-post-quantum": handle_migrate_post_quantum(args)
    elif args.command == "test": handle_test(args)
    else:
        play_intro()
        console.print("[bold blue]Hatchback CLI[/bold blue]")
        console.print("Usage: hatchback [command] [options]")
        console.print("\nAvailable commands:")
        console.print("  [green]init[/green]      Initialize a new project")
        console.print("  [green]run[/green]       Run the development server")
        console.print("  [green]migrate[/green]   Manage database migrations")
        console.print("  [green]make[/green]      Scaffold a new resource")
        console.print("  [green]remove[/green]    Remove a scaffolded resource or module")
        console.print("  [green]add[/green]       Install an optional module (stripe, docker, ...)")
        console.print("  [green]seed[/green]      Seed database with default data")
        console.print("  [green]inspect[/green]   Inspect existing DB and scaffold")
        console.print("  [green]upgrade[/green]               Sync latest skills and infra files")
        console.print("  [green]migrate-post-quantum[/green]  Migrate a pre-0.4.0 project to post-quantum auth")
        console.print("  [green]test[/green]                  Run tests")
        console.print("\nRun 'hatchback [command] --help' for more information.")

if __name__ == "__main__":
    main()
