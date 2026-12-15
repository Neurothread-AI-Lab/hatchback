import os
import re
import secrets
import shutil
import subprocess
import sys

from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.text import Text

from ..modules import ModuleError, install_module
from ..utils import console, get_venv_executable, play_intro


def _render_env_file(
    env_example_content: str,
    *,
    db_name: str,
    secret_key: str,
    configure_pq_paths: bool = False,
) -> str:
    """Render initial .env content line-by-line from .env.example."""
    lines = env_example_content.splitlines()
    rendered: list[str] = []
    seen_db = False
    seen_secret = False
    seen_pq_sign = False
    seen_pq_pub = False

    for line in lines:
        stripped = line.lstrip()
        if re.match(r"^DATABASE_NAME=", stripped):
            rendered.append(f"DATABASE_NAME={db_name}")
            seen_db = True
        elif re.match(r"^#?\s*SECRET_KEY=", stripped):
            rendered.append(f"SECRET_KEY={secret_key}")
            seen_secret = True
        elif configure_pq_paths and re.match(r"^#?\s*PQ_SIGNING_KEY_PATH=", stripped):
            rendered.append("PQ_SIGNING_KEY_PATH=keys/pq_private.json")
            seen_pq_sign = True
        elif configure_pq_paths and re.match(r"^#?\s*PQ_PUBLIC_KEY_PATH=", stripped):
            rendered.append("PQ_PUBLIC_KEY_PATH=keys/pq_public.json")
            seen_pq_pub = True
        else:
            rendered.append(line)

    if not seen_db:
        rendered.append(f"DATABASE_NAME={db_name}")
    if not seen_secret:
        rendered.append(f"SECRET_KEY={secret_key}")
    if configure_pq_paths:
        if not seen_pq_sign:
            rendered.append("PQ_SIGNING_KEY_PATH=keys/pq_private.json")
        if not seen_pq_pub:
            rendered.append("PQ_PUBLIC_KEY_PATH=keys/pq_public.json")

    return "\n".join(rendered) + "\n"


def _configure_pq_paths_in_env(env_path: str) -> None:
    """Uncomment or set PQ_SIGNING_KEY_PATH and PQ_PUBLIC_KEY_PATH in .env."""
    with open(env_path, "r", encoding="utf-8") as f:
        content = f.read()

    lines = content.splitlines()
    updated: list[str] = []
    seen_sign = False
    seen_pub = False

    for line in lines:
        stripped = line.lstrip()
        if re.match(r"^#?\s*PQ_SIGNING_KEY_PATH=", stripped):
            updated.append("PQ_SIGNING_KEY_PATH=keys/pq_private.json")
            seen_sign = True
        elif re.match(r"^#?\s*PQ_PUBLIC_KEY_PATH=", stripped):
            updated.append("PQ_PUBLIC_KEY_PATH=keys/pq_public.json")
            seen_pub = True
        else:
            updated.append(line)

    if not seen_sign:
        updated.append("PQ_SIGNING_KEY_PATH=keys/pq_private.json")
    if not seen_pub:
        updated.append("PQ_PUBLIC_KEY_PATH=keys/pq_public.json")

    with open(env_path, "w", encoding="utf-8") as f:
        f.write("\n".join(updated) + "\n")


def handle_init(args):
    play_intro()
    console.print(Panel(
        "Welcome to Hatchback!\n\n"
        "This tool will help you bootstrap a production-ready FastAPI application.\n",
        title="Guide", border_style="green"
    ))

    project_name = args.project_name
    if not project_name:
        project_name = Prompt.ask("[bold green]Enter project name[/bold green] (leave empty to use current directory)")

    db_name = Prompt.ask("[bold green]Enter database name[/bold green]", default="boilerplate_db")

    should_install = args.install if args.install or args.no_install else Confirm.ask(
        "[bold green]Create virtual environment and install requirements?[/bold green]", default=True
    )

    use_uv = False
    if should_install:
        uv_path = shutil.which("uv")
        if args.use_uv:
            if not uv_path:
                console.print("[yellow]Warning: --use-uv specified but 'uv' not found. Falling back to pip.[/yellow]")
            else:
                use_uv = True
        elif uv_path:
            use_uv = Confirm.ask("[bold green]uv found! Use uv for faster installation?[/bold green]", default=True)

    should_include_docker = args.docker if args.docker or args.no_docker else Confirm.ask(
        "[bold green]Include Docker files?[/bold green]", default=True
    )
    should_include_stripe = args.stripe if args.stripe or args.no_stripe else Confirm.ask(
        "[bold green]Include Stripe payment integration?[/bold green]", default=False
    )

    package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    template_dir = os.path.join(package_dir, "template")
    target_dir = os.path.join(os.getcwd(), project_name) if project_name else os.getcwd()

    console.print(f"\n🚗 Revving up your new FastAPI + Postgres backend in [bold yellow]{target_dir}[/bold yellow]...")

    try:
        with console.status("[bold green]Configuring FastAPI structure...[/bold green]", spinner="dots"):
            shutil.copytree(template_dir, target_dir, dirs_exist_ok=True)

            # Create .env file with chosen DB name and generated secret key
            env_example_path = os.path.join(target_dir, ".env.example")
            env_path = os.path.join(target_dir, ".env")
            if os.path.exists(env_example_path):
                with open(env_example_path, "r", encoding="utf-8") as f:
                    env_content = f.read()
                secret_key = secrets.token_urlsafe(48)
                rendered_env = _render_env_file(
                    env_content,
                    db_name=db_name,
                    secret_key=secret_key,
                    configure_pq_paths=False,
                )
                with open(env_path, "w", encoding="utf-8") as f:
                    f.write(rendered_env)

            if should_include_docker:
                try:
                    install_module("docker", target_dir)
                except ModuleError as e:
                    console.print(f"[yellow]Warning: could not install Docker module: {e}[/yellow]")

            if should_include_stripe:
                try:
                    install_module("stripe", target_dir)
                except ModuleError as e:
                    console.print(f"[yellow]Warning: could not install Stripe module: {e}[/yellow]")

        console.print("[bold green]✅ Configuring FastAPI structure...[/bold green]")
        if should_include_docker:
            console.print("[bold green]✅ Configuring Docker Compose services...[/bold green]")
        console.print("[bold green]✅ Configuring Alembic migrations environment...[/bold green]")
        if should_include_stripe:
            console.print("[bold green]✅ Configuring Stripe payment integration...[/bold green]")

        pq_keys_generated = False
        if should_install:
            venv_dir = os.path.join(target_dir, "venv")
            if use_uv:
                with console.status("[bold green]Creating virtual environment with uv...[/bold green]", spinner="dots"):
                    subprocess.run(["uv", "venv", venv_dir], check=True, capture_output=True)
            else:
                with console.status("[bold green]Creating virtual environment...[/bold green]", spinner="dots"):
                    subprocess.run([sys.executable, "-m", "venv", venv_dir], check=True)
            console.print("[bold green]✓ Virtual environment created.[/bold green]")

            with console.status("[bold green]Installing requirements...[/bold green]", spinner="dots"):
                if use_uv:
                    venv_python = os.path.join(venv_dir, "Scripts", "python.exe") if os.name == 'nt' else os.path.join(venv_dir, "bin", "python")
                    subprocess.run(["uv", "pip", "install", "-p", venv_python, "-r", os.path.join(target_dir, "requirements.txt")], check=True, capture_output=True)
                else:
                    pip_exe = os.path.join(venv_dir, "Scripts", "pip") if os.name == 'nt' else os.path.join(venv_dir, "bin", "pip")
                    subprocess.run([pip_exe, "install", "-r", os.path.join(target_dir, "requirements.txt")], check=True, capture_output=True)
            console.print("[bold green]✓ Dependencies installed.[/bold green]")

            venv_python = get_venv_executable("python", target_dir)
            if venv_python == "python":
                venv_python = sys.executable
            with console.status("[bold green]Generating post-quantum signing keys...[/bold green]", spinner="dots"):
                subprocess.run(
                    [venv_python, "-m", "app.security.keys", "generate", "--out-dir", "keys"],
                    cwd=target_dir,
                    check=True,
                    capture_output=True,
                )
            if os.path.exists(env_path):
                _configure_pq_paths_in_env(env_path)
            pq_keys_generated = True
            console.print("[bold green]✓ Post-quantum signing keys generated in keys/.[/bold green]")

        db_started = False
        if should_include_docker and Confirm.ask(
            "[bold green]Start database container now?[/bold green]", default=True
        ):
                try:
                    with console.status("[bold green]Starting database container...[/bold green]", spinner="dots"):
                        subprocess.run(["docker-compose", "up", "-d", "db"], cwd=target_dir, check=True, capture_output=True)
                    console.print("[bold green]✓ Database container started.[/bold green]")
                    db_started = True
                except subprocess.CalledProcessError:
                    console.print("[yellow]Warning: Failed to start Docker container. Make sure Docker is running.[/yellow]")
                except FileNotFoundError:
                    console.print("[yellow]Warning: docker-compose not found.[/yellow]")

        console.print(Panel("[bold green]✨ HATCHBACK COMPLETE! Your backend is ready to drive. ✨[/bold green]", expand=False))

        console.print("\n[bold blue]Hatchback CLI[/bold blue]")
        console.print("Usage: hatchback")
        console.print("\nAvailable commands:")
        console.print("  [green]init[/green]      Initialize a new project")
        console.print("  [green]add[/green]       Install an optional module (e.g. stripe, docker)")
        console.print("  [green]run[/green]       Run the development server")
        console.print("  [green]migrate[/green]   Manage database migrations")
        console.print("  [green]make[/green]      Scaffold a new resource")
        console.print("  [green]remove[/green]    Remove a scaffolded resource or installed module")
        console.print("  [green]seed[/green]      Seed the database with initial data")
        console.print("  [green]inspect[/green]   Inspect existing DB and scaffold")
        console.print("  [green]upgrade[/green]   Sync latest skills and infra files")
        console.print("  [green]test[/green]      Run the test suite")
        console.print("\nRun 'hatchback --help' for more information.")

        next_steps = Text()
        next_steps.append("\n🚗 --- Next Steps --- 🚗\n", style="bold underline")
        if project_name:
            next_steps.append(f"- cd {project_name}\n")

        if should_include_docker and not db_started:
            next_steps.append("- docker-compose up -d db\n")
        elif not should_include_docker:
            next_steps.append("- (Ensure your Postgres database is running)\n")

        if not pq_keys_generated:
            venv_py_hint = (
                "venv\\Scripts\\python" if os.name == "nt" else "venv/bin/python"
            )
            next_steps.append(
                f"- {venv_py_hint} -m app.security.keys generate --out-dir keys  "
                "# then uncomment PQ_SIGNING_KEY_PATH & PQ_PUBLIC_KEY_PATH in .env\n"
            )
        next_steps.append("- hatchback migrate create -m 'init'\n")
        next_steps.append("- hatchback migrate apply\n")
        next_steps.append("- hatchback seed\n")
        next_steps.append("- hatchback run\n")
        if should_include_stripe:
            next_steps.append("\n[bold]Stripe:[/bold] set STRIPE_API_KEY and STRIPE_WEBHOOK_SECRET in .env.\n")
            next_steps.append("Tables 'plans', 'subscriptions', 'payments' will be created by the initial migration above.\n")
        console.print(next_steps)

    except subprocess.CalledProcessError as e:
        console.print(f"[bold red]Error running command:[/bold red] {e.cmd}")
        if e.stderr:
            console.print(f"[red]{e.stderr.decode()}[/red]")
        if e.stdout:
            console.print(f"[dim]{e.stdout.decode()}[/dim]")
        sys.exit(1)
    except Exception as e:  # noqa: BLE001
        console.print(f"[bold red]Error initializing project:[/bold red] {e}")
        sys.exit(1)
