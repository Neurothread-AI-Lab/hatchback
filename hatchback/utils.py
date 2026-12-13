import os

from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

console = Console()


# ANSI-Shadow block lettering for "HATCHBACK", stacked on two rows so it
# fits comfortably in an 80-column terminal (matches the look of the Claude
# Code / Copilot CLI splash screens).
_LOGO = r"""
██╗  ██╗  █████╗  ████████╗  ██████╗ ██╗  ██╗
██║  ██║ ██╔══██╗ ╚══██╔══╝ ██╔════╝ ██║  ██║
███████║ ███████║    ██║    ██║      ███████║
██╔══██║ ██╔══██║    ██║    ██║      ██╔══██║
██║  ██║ ██║  ██║    ██║    ╚██████╗ ██║  ██║
╚═╝  ╚═╝ ╚═╝  ╚═╝    ╚═╝     ╚═════╝ ╚═╝  ╚═╝
██████╗   █████╗   ██████╗ ██╗  ██╗
██╔══██╗ ██╔══██╗ ██╔════╝ ██║ ██╔╝
██████╔╝ ███████║ ██║      █████╔╝
██╔══██╗ ██╔══██║ ██║      ██╔═██╗
██████╔╝ ██║  ██║ ╚██████╗ ██║  ██╗
╚═════╝  ╚═╝  ╚═╝  ╚═════╝ ╚═╝  ╚═╝
"""


def play_intro():
    """Render the Hatchback CLI logo (static, no animation)."""
    body = Text()
    body.append("  Welcome to\n", style="dim")
    body.append(_LOGO, style="bold cyan")
    body.append("  The All-in-One Full-Stack Backend Solution\n", style="bold cyan")

    console.print(
        Panel(
            body,
            border_style="magenta",
            box=box.HEAVY,
            padding=(0, 2),
            expand=False,
        )
    )


def get_venv_executable(name, base_dir=None):
    """Returns the path to the executable in the virtual environment if it exists."""
    venv_root = os.path.join(base_dir, "venv") if base_dir else "venv"
    if os.name == 'nt':
        path = os.path.join(venv_root, "Scripts", name + ".exe")
    else:
        path = os.path.join(venv_root, "bin", name)
    if os.path.exists(path):
        return path
    return name

def to_pascal_case(snake_str):
    return "".join(x.capitalize() for x in snake_str.lower().split("_"))
