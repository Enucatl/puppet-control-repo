#!/usr/bin/env python3
from __future__ import annotations

import argparse
import dataclasses
import json
import shlex
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, "/usr/local/lib")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import proxmox_orchestration

CommandError = proxmox_orchestration.CommandError
Runner = proxmox_orchestration.Runner


class GuestCommandError(CommandError):
    """Report failure after the guest agent confirms the process has exited."""


@dataclasses.dataclass(frozen=True)
class Config:
    dropbear_host: str = "dropbear.proxmox-cortex.home.arpa"
    proxmox_host: str = "proxmox-cortex.home.arpa"
    vm_host: str = "cerebrum.home.arpa"
    guest_user: str = "user"
    vm_id: int = 230
    mac: str = "30:56:0f:5e:a9:de"
    broadcast: str = "10.0.0.255"
    compose_dir: str = "/opt/docker/vllm"
    compose_env_files: str = "../.env,./.env"
    compose_profile: str = "extraction"
    window_seconds: int = 3600
    model_start_timeout: int = 600
    vault_path: str = "kv/wolf"
    vault_field: str = "proxmox-cortex"
    vault_addr: str = "https://vault.home.arpa:8200"
    vault_cacert: str = "/etc/ssl/certs/ca-certificates.crt"
    vault_cert_role: str = "puppet-wolf"
    certname: str = "proxmox.home.arpa"
    lock_file: str = "/run/vllm-weekly-window.lock"
    command_timeout: int = 60
    dry_run: bool = False


class Orchestrator:
    def __init__(self, config: Config, runner: Runner) -> None:
        self.config = config
        self.runner = runner
        self.woke_host = False
        self.reliable_proxmox_ssh = False
        self.started_vm = False
        self.started_services: list[str] = []
        self.worker_running = False

    def run(self) -> int:
        try:
            if proxmox_orchestration.port_open(
                self.runner, self.config.proxmox_host, 22, timeout=2
            ):
                print("Proxmox SSH is already reachable")
            else:
                password = proxmox_orchestration.read_vault_secret(
                    self.config, self.runner
                )
                proxmox_orchestration.wake_and_unlock(
                    self.config, self.runner, password
                )
                self.woke_host = True
            self.reliable_proxmox_ssh = True

            self.ensure_vm_running()
            proxmox_orchestration.wait_for_port(
                self.runner, self.config.vm_host, 22, "guest SSH", 300, 5
            )
            selected = self.guest_exec(
                self.compose_command("config --services")
            ).stdout.split()
            already_running = self.guest_exec(
                self.compose_command("ps --services --filter status=running")
            ).stdout.split()
            self.started_services = sorted(set(selected) - set(already_running))
            self.compose_up()
            deadline = time.monotonic() + self.config.window_seconds
            while True:
                self.worker_running = True
                try:
                    worker = self.guest_exec(
                        f"cd {shlex.quote(self.config.compose_dir + '/paperless-workstation')} && "
                        "docker compose run --rm --no-deps workstation --once",
                        timeout=0,
                    )
                except GuestCommandError:
                    self.worker_running = False
                    raise
                self.worker_running = False
                if worker.stdout:
                    print(worker.stdout, end="", flush=True)
                if worker.stderr:
                    print(worker.stderr, end="", file=sys.stderr, flush=True)
                remaining = deadline - time.monotonic()
                if self.config.dry_run or remaining <= 0:
                    break
                time.sleep(min(30, remaining))
                if time.monotonic() >= deadline:
                    break
            return 0
        except Exception as error:
            print(f"vLLM weekly window failed: {error}", file=sys.stderr)
            return 1
        finally:
            self.cleanup()

    def ensure_vm_running(self) -> None:
        status = self.proxmox_ssh([f"qm status {self.config.vm_id}"], check=False)
        if "status: running" in status.stdout:
            print(f"VM {self.config.vm_id} is already running")
            return
        self.proxmox_ssh([f"qm start {self.config.vm_id}"], timeout=120)
        self.started_vm = True

    def compose_up(self) -> None:
        """Wait for the selected profile's own healthchecks without recreating services."""
        self.guest_exec(
            self.compose_command(
                f"up --wait --wait-timeout {self.config.model_start_timeout} --no-recreate"
            ),
            timeout=self.config.model_start_timeout + 30,
        )

    def cleanup(self) -> None:
        if self.worker_running:
            print(
                "Worker completion is uncertain; leaving models, VM and host running",
                file=sys.stderr,
            )
            return
        if self.started_services:
            try:
                services = " ".join(shlex.quote(name) for name in self.started_services)
                self.guest_exec(
                    self.compose_command(f"stop {services}"), timeout=300, check=False
                )
            except Exception as error:
                print(f"compose cleanup failed: {error}", file=sys.stderr)

        if self.started_vm and self.reliable_proxmox_ssh:
            try:
                self.proxmox_ssh([f"qm shutdown {self.config.vm_id}"], check=False)
            except Exception as error:
                print(f"VM shutdown cleanup failed: {error}", file=sys.stderr)

        if self.woke_host and self.reliable_proxmox_ssh:
            try:
                self.proxmox_ssh(
                    ["shutdown -h now 'vLLM weekly window complete'"], check=False
                )
            except Exception as error:
                print(f"host shutdown cleanup failed: {error}", file=sys.stderr)

    def compose_command(self, action: str) -> str:
        return (
            f"cd {self.config.compose_dir} && "
            f"COMPOSE_ENV_FILES={self.config.compose_env_files} "
            f"docker compose --profile {self.config.compose_profile} {action}"
        )

    def proxmox_ssh(
        self,
        remote_commands: Sequence[str],
        *,
        timeout: int | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        return proxmox_orchestration.proxmox_ssh(
            self.config,
            self.runner,
            remote_commands,
            timeout=timeout,
            check=check,
        )

    def guest_exec(
        self, command: str, *, timeout: int | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        guest_command = (
            f"qm guest exec {self.config.vm_id} --timeout 0 -- /bin/su - "
            f"{shlex.quote(self.config.guest_user)} -c {shlex.quote(command)}"
        )
        result = self.proxmox_ssh(
            [guest_command],
            timeout=timeout,
            check=check,
        )
        if result.returncode != 0 or self.config.dry_run:
            return result
        payload = json.loads(result.stdout)
        if not payload.get("exited"):
            raise RuntimeError("Guest command did not complete")
        completed = subprocess.CompletedProcess(
            result.args,
            payload.get("exitcode", 1),
            payload.get("out-data", ""),
            payload.get("err-data", ""),
        )
        if check and completed.returncode != 0:
            raise GuestCommandError(result.args, completed)
        return completed


def parse_args(argv: Sequence[str]) -> Config:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dropbear-host", default=Config.dropbear_host)
    parser.add_argument("--proxmox-host", default=Config.proxmox_host)
    parser.add_argument("--vm-host", default=Config.vm_host)
    parser.add_argument("--guest-user", default=Config.guest_user)
    parser.add_argument("--vm-id", type=int, default=Config.vm_id)
    parser.add_argument("--mac", default=Config.mac)
    parser.add_argument("--broadcast", default=Config.broadcast)
    parser.add_argument("--compose-dir", default=Config.compose_dir)
    parser.add_argument("--compose-env-files", default=Config.compose_env_files)
    parser.add_argument("--compose-profile", default=Config.compose_profile)
    parser.add_argument("--window-seconds", type=int, default=Config.window_seconds)
    parser.add_argument(
        "--model-start-timeout", type=int, default=Config.model_start_timeout
    )
    parser.add_argument("--vault-path", default=Config.vault_path)
    parser.add_argument("--vault-field", default=Config.vault_field)
    parser.add_argument("--vault-cert-role", default=Config.vault_cert_role)
    parser.add_argument("--certname", default=Config.certname)
    parser.add_argument("--lock-file", default=Config.lock_file)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    return Config(**vars(args))


def main(argv: Sequence[str] | None = None) -> int:
    config = parse_args(argv or sys.argv[1:])
    try:
        lock = proxmox_orchestration.acquire_lock(
            config.lock_file, "another vLLM weekly window is already active"
        )
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 75
    with lock:
        return Orchestrator(config, Runner(config)).run()


if __name__ == "__main__":
    raise SystemExit(main())
