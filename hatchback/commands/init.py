import os
import shutil
import sys
import subprocess
import secrets
from rich.prompt import Prompt, Confirm
from rich.panel import Panel
from rich.text import Text
from ..utils import console, play_intro
from ..modules import install_module, ModuleError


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

    db_name = Prompt.ask("[bold green]Enter database name[/bold green]", default="app_db")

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
                with open(env_example_path, "r") as f:
                    env_content = f.read()
                if "DATABASE_NAME=" in env_content:
                    env_content = env_content.replace("DATABASE_NAME=boilerplate_db", f"DATABASE_NAME={db_name}")
                else:
                    env_content += f"\nDATABASE_NAME={db_name}\n"
                secret_key = secrets.token_urlsafe(32)
                if "SECRET_KEY=" in env_content:
                    lines = env_content.splitlines()
                    env_content = "\n".join(
                        f"SECRET_KEY={secret_key}" if line.startswith("SECRET_KEY=") else line
                        for line in lines
                    ) + "\n"
                else:
                    env_content += f"\nSECRET_KEY={secret_key}\n"
                with open(env_path, "w") as f:
                    f.write(env_content)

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

        db_started = False
        if should_include_docker:
            if Confirm.ask("[bold green]Start database container now?[/bold green]", default=True):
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
    except Exception as e:
        console.print(f"[bold red]Error initializing project:[/bold red] {e}")
        sys.exit(1)
