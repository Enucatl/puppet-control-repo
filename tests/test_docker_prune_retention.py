"""Exercise retention failures without touching the host Docker daemon."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PRUNE = ROOT / "modules/profile/files/cerebrum-docker-prune"


@pytest.mark.parametrize(
    "paddle_collision,steam_anchor,error",
    [
        (False, "sha256:steam created true ", ""),
        (False, "", "there is no previous anchor"),
        (False, "sha256:steam running true ", "Cannot verify puppet-retain-wolf-steam"),
        (
            False,
            "sha256:steam created false ",
            "Cannot verify puppet-retain-wolf-steam",
        ),
        (True, "sha256:steam created true ", "references sha256:wrong"),
    ],
)
def test_retention_on_steam_pull_failure(
    tmp_path: Path, paddle_collision: bool, steam_anchor: str, error: str
) -> None:
    """Require verified anchors before pruning after a failed Steam pull."""
    anchors = tmp_path / "anchors"
    anchors.mkdir()
    (anchors / "puppet-retain-paddle-recognition").write_text(
        "sha256:older-paddle created true \n"
    )
    if paddle_collision:
        (anchors / "puppet-retain-paddle-new-paddle").write_text(
            "sha256:wrong created paddle true\n"
        )
    if steam_anchor:
        (anchors / "puppet-retain-wolf-steam-steam").write_text(steam_anchor + "\n")

    uptime = tmp_path / "cut"
    uptime.write_text("#!/bin/sh\necho 900\n")
    uptime.chmod(0o755)
    fake = tmp_path / "docker"
    fake.write_text(
        """#!/bin/sh
set -eu
printf '%s\\n' "$*" >> "$CALLS"
case "$1 $2" in
  'image inspect')
    [ "$5" = "paddle:pin" ] && echo sha256:new-paddle ;;
  'container ls')
    ls "$ANCHORS" ;;
  'container inspect')
    if [ "$#" -eq 3 ]; then test -f "$ANCHORS/$3"; else cat "$ANCHORS/$5"; fi ;;
  'container rm')
    rm "$ANCHORS/$3" ;;
  'container create')
    test "$3 $6 $7 $8" = '--pull=never --label puppet_keep_image=true --label'
    owner=${9#puppet_image_anchor=}
    for image do :; done
    printf '%s created %s true\\n' "$image" "$owner" > "$ANCHORS/$5" ;;
  'pull steam:edge') exit 1 ;;
  'system prune') exit 0 ;;
  *) exit 99 ;;
esac
"""
    )
    fake.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["/bin/sh", str(PRUNE)],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "ANCHORS": str(anchors),
            "CALLS": str(calls),
            "PADDLE_IMAGE": "paddle:pin",
            "STEAM_IMAGE": "steam:edge",
        },
        capture_output=True,
        text=True,
        check=False,
    )

    commands = calls.read_text().splitlines()
    if not error:
        assert result.returncode == 0, result.stderr
        assert "Cannot refresh steam:edge" in result.stderr
        assert commands[-1] == (
            "system prune --all --force --filter until=24h "
            "--filter label!=puppet_keep_image=true"
        )
        assert sorted(path.name for path in anchors.iterdir()) == [
            "puppet-retain-paddle-new-paddle",
            "puppet-retain-steam-steam",
        ]
        for replacement, legacy in (
            ("puppet-retain-paddle-new-paddle", "puppet-retain-paddle-recognition"),
            ("puppet-retain-steam-steam", "puppet-retain-wolf-steam-steam"),
        ):
            retired = commands.index(f"container rm {legacy}")
            assert any(
                command.startswith("container inspect --format ")
                and command.endswith(f" {replacement}")
                for command in commands[:retired]
            )
    else:
        assert result.returncode != 0
        assert error in result.stderr
        assert not any(command.startswith("system prune ") for command in commands)
