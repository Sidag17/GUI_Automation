"""Raspberry Pi SSH audio playback (ffplay) — never uses Commander/Studio GUI."""

from __future__ import annotations

import time
from pathlib import Path

from .configuration import (
    PROJECT_ROOT,
    RASPI_AUDIO_LOCAL_DIR,
    RASPI_AUDIO_PASSWORD,
    RASPI_AUDIO_PLAY_CMD,
    RASPI_AUDIO_PORT,
    RASPI_AUDIO_PRIVATE_KEY,
    RASPI_AUDIO_REMOTE,
    RASPI_AUDIO_REMOTE_DIR,
    RASPI_AUDIO_STOP_CMD,
    RASPI_AUDIO_USERNAME,
)


class RaspiAudioController:
    """
    Play on.m4a / off.m4a on a lab Raspberry Pi over SSH.

    Same approach as utf_app_mlsw raspi_audio_controller:
      ensure file on Pi → ffplay -nodisp -autoexit → pkill -9 ffplay
    """

    CLIP_FILES = {
        "on": "on.m4a",
        "off": "off.m4a",
    }

    def __init__(
        self,
        remote=None,
        username=None,
        password=None,
        private_key_path=None,
        port=None,
        local_audio_dir=None,
        remote_audio_dir=None,
        play_cmd=None,
        stop_cmd=None,
    ):
        self.remote = str(remote or RASPI_AUDIO_REMOTE).strip()
        self.username = str(username or RASPI_AUDIO_USERNAME).strip()
        self.password = str(password if password is not None else RASPI_AUDIO_PASSWORD)
        self.private_key_path = str(
            private_key_path if private_key_path is not None else RASPI_AUDIO_PRIVATE_KEY
        ).strip()
        self.port = int(port if port is not None else RASPI_AUDIO_PORT)
        self.local_audio_dir = Path(
            local_audio_dir or RASPI_AUDIO_LOCAL_DIR
        )
        if not self.local_audio_dir.is_absolute():
            self.local_audio_dir = PROJECT_ROOT / self.local_audio_dir
        self.remote_audio_dir = str(
            remote_audio_dir or RASPI_AUDIO_REMOTE_DIR
        ).rstrip("/")
        self.play_cmd = str(play_cmd or RASPI_AUDIO_PLAY_CMD).strip()
        self.stop_cmd = str(stop_cmd or RASPI_AUDIO_STOP_CMD).strip()
        self._client = None

        if not self.remote or not self.username:
            raise RuntimeError(
                "raspi_audio_controller requires remote + username in "
                "config/settings.yaml"
            )

    def _require_paramiko(self):
        try:
            import paramiko  # noqa: F401
        except ImportError as error:
            raise RuntimeError(
                "paramiko is required for Raspberry Pi audio playback. "
                "Install with: pip install paramiko"
            ) from error
        import paramiko

        return paramiko

    def connect(self):
        """Open SSH session to the Pi (idempotent)."""
        if self._client is not None:
            return self._client

        paramiko = self._require_paramiko()
        print(
            "Connecting Raspberry Pi audio controller:",
            f"{self.username}@{self.remote}:{self.port}",
        )
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        connect_kwargs = {
            "hostname": self.remote,
            "port": self.port,
            "username": self.username,
            "allow_agent": False,
            "look_for_keys": False,
            "timeout": 20,
        }
        if self.private_key_path:
            key_path = Path(self.private_key_path)
            if not key_path.is_file():
                raise RuntimeError(
                    f"raspi_audio private key not found: {key_path}"
                )
            connect_kwargs["key_filename"] = str(key_path)
        elif self.password:
            connect_kwargs["password"] = self.password
        else:
            raise RuntimeError(
                "raspi_audio_controller needs password or private_key_path"
            )

        client.connect(**connect_kwargs)
        self._client = client
        print("Raspberry Pi SSH connected.")
        return client

    def close(self):
        """Close SSH session."""
        if self._client is None:
            return
        try:
            self._client.close()
        except Exception:
            pass
        self._client = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            self.stop()
        except Exception as error:
            print("Warning: Pi audio stop on exit failed:", error)
        self.close()
        return False

    def _exec(self, command, check=False, timeout=60):
        client = self.connect()
        print("Pi SSH:", command)
        stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        exit_status = stdout.channel.recv_exit_status()
        out = (stdout.read() or b"").decode("utf-8", errors="replace").strip()
        err = (stderr.read() or b"").decode("utf-8", errors="replace").strip()
        if check and exit_status != 0:
            raise RuntimeError(
                f"Pi SSH command failed (exit={exit_status}): {command}\n"
                f"stdout={out}\nstderr={err}"
            )
        return exit_status, out, err

    def _remote_path(self, filename):
        return f"{self.remote_audio_dir}/{filename}"

    def ensure_audio_files(self, clips=("on", "off")):
        """
        Ensure on.m4a / off.m4a exist under remote_audio_dir.
        Always SFTP-put from local_audio_dir so Pi clips stay in sync.
        """
        self.connect()
        self._exec(f"mkdir -p '{self.remote_audio_dir}'", check=True)

        sftp = self._client.open_sftp()
        try:
            for clip in clips:
                filename = self.CLIP_FILES.get(str(clip).lower())
                if not filename:
                    raise ValueError(f"Unknown audio clip: {clip!r}")
                local = self.local_audio_dir / filename
                if not local.is_file():
                    raise RuntimeError(
                        f"Local audio file missing: {local}\n"
                        "Expected on.m4a / off.m4a under common/audio."
                    )
                remote = self._remote_path(filename)
                print(f"Uploading audio to Pi: {local} -> {remote}")
                sftp.put(str(local), remote)
        finally:
            try:
                sftp.close()
            except Exception:
                pass
        return True

    def stop(self):
        """Stop any running ffplay on the Pi."""
        cmd = self.stop_cmd or "pkill -9 ffplay"
        # pkill returns non-zero when nothing matched — that is OK.
        self._exec(cmd, check=False)
        time.sleep(0.2)
        return True

    def play(self, clip, wait_start_seconds=0.5):
        """
        Start ffplay for on.m4a or off.m4a in the background on the Pi.

        Does not block for the full clip duration so VCOM capture can run
        while audio is playing.
        """
        key = str(clip or "").strip().lower()
        filename = self.CLIP_FILES.get(key)
        if not filename:
            raise ValueError(f"Unknown audio clip: {clip!r} (use 'on' or 'off')")

        remote = self._remote_path(filename)
        self.ensure_audio_files(clips=(key,))
        self.stop()

        # Background play; -autoexit ends when the file finishes.
        # Quote path for bash; remote dir is always /tmp/audio/*.m4a.
        remote_cmd = (
            "nohup "
            f"{self.play_cmd} '{remote}' "
            ">/dev/null 2>&1 </dev/null &"
        )
        self._exec(f"bash -lc \"{remote_cmd}\"", check=False)
        time.sleep(float(wait_start_seconds))
        print(f"Pi audio playing: {filename}")
        return True
