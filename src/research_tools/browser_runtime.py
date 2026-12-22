"""Local Chromium launch boundary for synchronous and asynchronous Playwright."""
import ctypes
import os
import sys

_ANTIGRAVITY_CA_ENV_KEYS = (
    'SSL_CERT_FILE',
    'REQUESTS_CA_BUNDLE',
    'CURL_CA_BUNDLE',
    'AWS_CA_BUNDLE',
    'NODE_EXTRA_CA_CERTS',
    'PIP_CERT',
    'GIT_SSL_CAINFO',
    'npm_config_cafile',
    'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH',
)


class BrowserLaunchBlocked(RuntimeError):
    """The runtime cannot start a browser. No conclusion about the target."""


def _antigravity_agent_active(environ):
    value = environ.get('ANTIGRAVITY_AGENT')
    return isinstance(value, str) and value.strip().lower() not in ('', '0', 'false')


def _antigravity_sandbox_env(environ):
    """Match Antigravity macOS exebox sandbox markers without blocking unsandboxed runs."""
    return any(
        isinstance(environ.get(key), str)
        and environ[key].rsplit('/', 1)[-1].startswith('exebox-cert-')
        for key in _ANTIGRAVITY_CA_ENV_KEYS
    )


def _macos_mach_register_denied():
    """Check whether macOS Seatbelt denies mach-register for the current process."""
    pid = os.getpid()
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        libsystem = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        sandbox_check = libsystem.sandbox_check
        sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        sandbox_check.restype = ctypes.c_int
        return sandbox_check(pid, b'mach-register', 0) == 1
    except (OSError, AttributeError, TypeError, ValueError):
        return False


def restricted_browser_environment():
    """Match a known restriction, not a platform-wide ban on browser launches."""
    if sys.platform != 'darwin':
        return False
    if os.environ.get('CODEX_SANDBOX') == 'seatbelt':
        return True
    if not _antigravity_agent_active(os.environ):
        return False
    return _antigravity_sandbox_env(os.environ) or _macos_mach_register_denied()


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
