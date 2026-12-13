import subprocess
import sys
from ..utils import console, get_venv_executable

def handle_test(args):
    pytest_cmd = get_venv_executable("pytest")
    console.print("[bold green]Running tests...[/bold green]")
    try:
        result = subprocess.run([pytest_cmd], check=False)
    except subprocess.CalledProcessError as e:
        console.print("[bold red]Tests failed.[/bold red]")
        sys.exit(e.returncode or 1)
    except Exception as e:
        console.print(f"[bold red]Error running tests:[/bold red] {e}")
        sys.exit(1)

    if result.returncode != 0:
        console.print("[bold red]Tests failed.[/bold red]")
        sys.exit(result.returncode)
