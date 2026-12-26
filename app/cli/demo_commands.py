"""Run the API and the chat UI together on invented data."""

import os
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import httpx
import typer
from pydantic import ValidationError

from app.config import Settings

ROOT = Path(__file__).resolve().parents[2]

# These win over .env, so the demo never contacts SAP or a remote database.
DEMO_ENV = {
    "ENV": "development",
    "DEBUG": "false",
    "DEMO_MODE": "true",
    "DATABASE_URL": "sqlite+aiosqlite:///skillian.db",
}


def _fail(message: str) -> typer.Exit:
    typer.secho(message, fg="red", err=True)
    return typer.Exit(1)


def ollama_problem(settings: Settings) -> str | None:
    """Say why Ollama cannot be used, or None if it can."""
    try:
        response = httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=3)
        response.raise_for_status()
        models = [m["name"] for m in response.json()["models"]]
    except (httpx.HTTPError, ValueError, KeyError):
        return f"Ollama is not running at {settings.ollama_base_url}"
    if settings.ollama_model in models or f"{settings.ollama_model}:latest" in models:
        return None
    return f"Ollama does not have {settings.ollama_model} (it has: {', '.join(models) or 'none'})"


def anthropic_problem(settings: Settings) -> str | None:
    """Say why Claude cannot be used, or None if it can. This request is free of charge."""
    import anthropic

    try:
        with anthropic.Anthropic(api_key=settings.anthropic_api_key, timeout=10) as client:
            client.models.retrieve(settings.anthropic_model)
    except anthropic.AuthenticationError:
        return "Anthropic rejected ANTHROPIC_API_KEY."
    except anthropic.NotFoundError:
        default = Settings.model_fields["anthropic_model"].default
        return (
            f"Anthropic has no model {settings.anthropic_model}. "
            f"Set ANTHROPIC_MODEL={default} in .env."
        )
    except anthropic.APIError as e:
        return f"Could not reach Anthropic: {e}"
    return None


def _wait_until_up(url: str, processes: list[subprocess.Popen], timeout: float = 60) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and all(p.poll() is None for p in processes):
        try:
            if httpx.get(url, timeout=2).is_success:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    return False


def demo(
    port: int = typer.Option(8000, help="Port of the API"),
    ui_port: int = typer.Option(8501, help="Port of the chat UI"),
    browser: bool = typer.Option(True, help="Open the chat UI in the browser"),
) -> None:
    """Run the whole program on invented data. Needs no SAP, Docker or PostgreSQL."""
    os.chdir(ROOT)
    os.environ.update(DEMO_ENV)
    try:
        settings = Settings()
    except ValidationError as e:
        # Not str(e): that would print the settings, including passwords.
        raise _fail("; ".join(err["msg"] for err in e.errors())) from None

    if settings.llm_provider == "ollama" and (problem := ollama_problem(settings)):
        os.environ["LLM_PROVIDER"] = "scripted"
        typer.secho(
            f"{problem}.\nContinuing without an AI model: answers follow fixed rules. "
            "To use Claude, see README.md.",
            fg="yellow",
        )
    if settings.llm_provider == "anthropic" and (problem := anthropic_problem(settings)):
        raise _fail(problem)

    for number in (port, ui_port):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", number)) == 0:
                raise _fail(f"Port {number} is in use. Choose others with --port and --ui-port.")

    api_url, ui_url = f"http://localhost:{port}", f"http://localhost:{ui_port}"
    env = os.environ | {"BACKEND_URL": api_url, "API_KEY": settings.api_key or ""}
    local = "127.0.0.1"
    commands = [
        ["uvicorn", "main:app", "--host", local, "--port", str(port), "--log-level", "warning"],
        # Headless skips Streamlit's question for an email address on first use.
        ["streamlit", "run", "ui/chat.py", "--server.address", local, "--server.port", str(ui_port)]
        + ["--server.headless", "true", "--browser.gatherUsageStats", "false"],
    ]

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    processes: list[subprocess.Popen] = []
    try:
        for command in commands:
            processes.append(subprocess.Popen([sys.executable, "-m", *command], env=env))
        if not (
            _wait_until_up(f"{api_url}/api/v1/health", processes)
            and _wait_until_up(f"{ui_url}/_stcore/health", processes)
        ):
            raise _fail("The demo did not start. See the messages above.")
        typer.secho(f"\nSkillian demo: {ui_url}   (stop with Ctrl+C)\n", fg="green", bold=True)
        if browser:
            webbrowser.open(ui_url)
        while all(p.poll() is None for p in processes):
            time.sleep(0.5)
        raise _fail("The API or the chat UI stopped.")
    except KeyboardInterrupt:
        pass
    finally:
        # A second signal, such as an impatient Ctrl+C, must not interrupt the cleanup.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        for process in processes:
            process.terminate()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
