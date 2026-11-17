from __future__ import annotations

import dataclasses
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


MODULE_PATH = (
    Path(__file__).parents[1]
    / "modules"
    / "proxmox_workflows"
    / "files"
    / "proxmox_orchestration.py"
)
SPEC = importlib.util.spec_from_file_location("proxmox_orchestration", MODULE_PATH)
assert SPEC is not None
shared = importlib.util.module_from_spec(SPEC)
sys.modules["proxmox_orchestration"] = shared
assert SPEC.loader is not None
SPEC.loader.exec_module(shared)


@dataclasses.dataclass(frozen=True)
class Config:
    dropbear_host: str = "dropbear.proxmox-cortex.home.arpa"
    proxmox_host: str = "proxmox-cortex.home.arpa"
    mac: str = "30:56:0f:5e:a9:de"
    broadcast: str = "10.0.0.255"
    vault_path: str = "kv/wolf"
    vault_field: str = "proxmox-cortex"
    vault_addr: str = "https://vault.home.arpa:8200"
    vault_cacert: str = "/etc/ssl/certs/ca-certificates.crt"
    vault_cert_role: str = "puppet-wolf"
    certname: str = "proxmox.home.arpa"
    command_timeout: int = 60
    dry_run: bool = False


class FakeRunner:
    def __init__(self, responses: list[tuple[str, int, str]]) -> None:
        self.responses = responses
        self.commands: list[str] = []
        self.envs: list[dict[str, str] | None] = []
        self.inputs: list[str | None] = []

    def run(
        self,
        command: list[str],
        *,
        input_text: str | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
        check: bool = True,
        capture_output: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        del timeout, capture_output
        command_text = " ".join(command)
        self.commands.append(command_text)
        self.envs.append(env)
        self.inputs.append(input_text)
        if not self.responses:
            raise AssertionError(f"unexpected command: {command_text}")
        expected, returncode, stdout = self.responses.pop(0)
        if expected not in command_text:
            raise AssertionError(f"expected {expected!r}, got {command_text!r}")
        result = subprocess.CompletedProcess(command, returncode, stdout, "error")
        if check and returncode != 0:
            raise shared.CommandError(command, result)
        return result


class TestProxmoxOrchestration:
    def test_command_error_retains_both_output_streams(self) -> None:
        """Compose status on stderr must not hide the worker failure on stdout."""
        result = subprocess.CompletedProcess(
            ["worker"], 1, "operation failed\n", "container exited\n"
        )
        message = str(shared.CommandError(result.args, result))
        assert "operation failed" in message
        assert "container exited" in message

    def test_vault_secret_uses_cert_login_fallback(self) -> None:
        runner = FakeRunner(
            [
                ("vault kv get -field=proxmox-cortex kv/wolf", 1, ""),
                (
                    "vault login -client-cert=/etc/puppetlabs/puppet/ssl/certs/proxmox.home.arpa.pem",
                    0,
                    '{"auth":{"client_token":"token"}}',
                ),
                ("vault kv get -field=proxmox-cortex kv/wolf", 0, "secret\n"),
            ]
        )

        secret = shared.read_vault_secret(Config(), runner)

        assert secret == "secret"
        assert "name=puppet-wolf" in runner.commands[1].split()
        assert runner.envs[-1]["VAULT_TOKEN"] == "token"

    def test_lock_contention_raises_runtime_error(self, tmp_path: Path) -> None:
        lock_path = str(tmp_path / "lock")
        lock = shared.acquire_lock(lock_path, "busy")
        with lock, pytest.raises(RuntimeError, match="busy"):
            shared.acquire_lock(lock_path, "busy")

    def test_wait_for_port_polls_until_open(self) -> None:
        runner = FakeRunner(
            [
                ("nc -z -w 1 host 22", 1, ""),
                ("nc -z -w 1 host 22", 0, ""),
            ]
        )

        shared.wait_for_port(runner, "host", 22, "SSH", 5, 0)

        assert len(runner.commands) == 2

    def test_wake_and_unlock_command_order(self) -> None:
        runner = FakeRunner(
            [
                ("wakeonlan -i 10.0.0.255 30:56:0f:5e:a9:de", 0, ""),
                ("nc -z -w 1 dropbear.proxmox-cortex.home.arpa 2222", 0, ""),
                ("expect -", 0, ""),
                ("nc -z -w 1 proxmox-cortex.home.arpa 22", 0, ""),
            ]
        )

        shared.wake_and_unlock(Config(), runner, "secret")

        assert runner.commands == [
            "wakeonlan -i 10.0.0.255 30:56:0f:5e:a9:de",
            "nc -z -w 1 dropbear.proxmox-cortex.home.arpa 2222",
            "expect -",
            "nc -z -w 1 proxmox-cortex.home.arpa 22",
        ]

        expect_input = runner.inputs[2]
        assert expect_input is not None
        assert "log_user 0" in expect_input
        assert 'send "$env(SERVER_PASS)\\r"' in expect_input
        assert "log_user 1" not in expect_input
