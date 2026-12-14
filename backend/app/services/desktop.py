"""Windows notifications for reminders that come due while AURA is not open.

Used only when AURA runs on the person's own Windows computer. Text reaches
PowerShell through the environment, never through the command line.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import shutil
import subprocess
import sys

from ..config import config

logger = logging.getLogger(__name__)

_SCRIPT = """
$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode($env:AURA_TOAST_TITLE))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($env:AURA_TOAST_BODY))
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def _is_local_host() -> bool:
    if config.host == "localhost":
        return True
    try:
        return ipaddress.ip_address(config.host).is_loopback
    except ValueError:
        return False


def available() -> bool:
    return (
        sys.platform == "win32"
        and config.environment == "development"
        and _is_local_host()
        and shutil.which("powershell.exe") is not None
    )


def notify(title: str, body: str) -> bool:
    """Show a toast; True only if Windows accepted it."""
    if not available():
        return False
    environment = {**os.environ, "AURA_TOAST_TITLE": title[:100], "AURA_TOAST_BODY": body[:300]}
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
            env=environment, capture_output=True, timeout=15, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.warning("Desktop notification could not be started")
        return False
    if result.returncode != 0:
        logger.warning("Windows refused the desktop notification")
    return result.returncode == 0
