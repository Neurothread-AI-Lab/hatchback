"""`hbk add <module>` — install an optional module into an existing project."""
import os
from rich.table import Table
from rich.panel import Panel
from ..utils import console
from ..modules import (
    install_module,
    list_available_modules,
    list_installed_modules,
    is_installed,
    ModuleError,
)


def _is_hatchback_project(target_dir: str) -> bool:
    return os.path.isdir(os.path.join(target_dir, "app")) and os.path.isfile(
        os.path.join(target_dir, "requirements.txt")
    )


def _print_module_list(target_dir: str) -> None:
    installed = set(list_installed_modules(target_dir))
    table = Table(title="Available Hatchback modules")
    table.add_column("Module", style="bold cyan")
    table.add_column("Version", style="dim")
    table.add_column("Installed", justify="center")
    table.add_column("Description")
    for manifest in list_available_modules():
        name = manifest["name"]
        table.add_row(
            name,
            manifest.get("version", "-"),
            "[green]yes[/green]" if name in installed else "[dim]no[/dim]",
            manifest.get("description", ""),
        )
    console.print(table)


def handle_add(args):
    target_dir = os.getcwd()

    if args.list or not args.module:
        _print_module_list(target_dir)
        if not args.list and not args.module:
            console.print("\n[dim]Usage: hbk add <module>[/dim]")
        return

    if not _is_hatchback_project(target_dir):
        console.print(
            "[bold red]Error:[/bold red] this does not look like a Hatchback project "
            "(missing 'app/' or 'requirements.txt'). Run 'hbk init' first."
        )
        return

    module = args.module
    if is_installed(module, target_dir):
        console.print(f"[yellow]Module '{module}' is already installed.[/yellow]")
        return

    try:
        manifest = install_module(module, target_dir)
    except ModuleError as e:
        console.print(f"[bold red]Error:[/bold red] {e}")
        return
    except Exception as e:
        console.print(f"[bold red]Unexpected error installing '{module}':[/bold red] {e}")
        return

    console.print(Panel(
        f"[bold green]✅ Module '{module}' installed.[/bold green]",
        expand=False,
    ))

    summary_lines = []
    if manifest.get("requirements"):
        summary_lines.append(f"- requirements.txt: +{', '.join(manifest['requirements'])}")
    if manifest.get("env_vars"):
        summary_lines.append(f"- .env / .env.example: +{', '.join(manifest['env_vars'].keys())}")
    if manifest.get("routes"):
        summary_lines.append(f"- routes: +{', '.join(r['router_var'] for r in manifest['routes'])}")
    if manifest.get("models"):
        summary_lines.append(f"- models: +{', '.join(m['class'] for m in manifest['models'])}")
    if summary_lines:
        console.print("\n".join(summary_lines))

    next_steps = []
    if manifest.get("requirements"):
        next_steps.append("pip install -r requirements.txt")
    if manifest.get("models"):
        next_steps.append(f"hbk migrate create -m 'add {module} tables' && hbk migrate apply")
    if next_steps:
        console.print("\n[bold]Next steps:[/bold]")
        for step in next_steps:
            console.print(f"  - {step}")

    if manifest.get("post_install_message"):
        console.print(f"\n[dim]{manifest['post_install_message']}[/dim]")
