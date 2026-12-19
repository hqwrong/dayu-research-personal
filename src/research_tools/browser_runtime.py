"""Local Chromium launch boundary for synchronous and asynchronous Playwright."""
import os
import sys


class BrowserLaunchBlocked(RuntimeError):
    """The runtime cannot start a browser. No conclusion about the target."""


def restricted_browser_environment():
    """Match a known restriction, not a platform-wide ban on browser launches."""
    return sys.platform == 'darwin' and os.environ.get('CODEX_SANDBOX') == 'seatbelt'


def check_browser_launch():
    if restricted_browser_environment():
        raise BrowserLaunchBlocked(
            'macOS 受限沙箱内未启动 Chrome/Chromium。按 BROWSER_RUNTIME.md '
            '在本任务获准的可用环境接续。')


def launch_chromium(playwright, **options):
    """Return the browser or, for async Playwright, its launch coroutine."""
    check_browser_launch()
    return playwright.chromium.launch(**options)


def mach_launch_denied(error):
    """TargetClosedError alone also occurs on unrelated failures."""
    message = str(error)
    return all(token in message for token in (
        'MachPortRendezvousServer', 'bootstrap_check_in', 'Permission denied (1100)'
    ))


def launch_blocker(error):
    """Classify launch failures only. A crash need not be a permission denial."""
    if mach_launch_denied(error):
        return 'mach_permission_denied'
    if any(signal in str(error) for signal in ('signal=SIGABRT', 'signal=SIGTRAP')):
        return 'browser_launch_crash'
    return None
