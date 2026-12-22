"""Browser launch policy tests with no real process, page or network."""
import asyncio
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from src.research_tools import browser_runtime as runtime, capture, document_preview, html_evidence


class BrowserRuntimeTests(unittest.TestCase):
    def test_known_environment_prevents_first_launch_in_both_modes(self):
        driver = Mock()
        with patch.object(runtime, 'os') as os, patch.object(runtime, 'sys') as system:
            system.platform = 'darwin'
            os.environ = {'CODEX_SANDBOX': 'seatbelt'}
            for headless in (True, False):
                with self.assertRaises(runtime.BrowserLaunchBlocked):
                    runtime.launch_chromium(driver, headless=headless)
            driver.chromium.launch.assert_not_called()
            system.platform = 'linux'
            self.assertFalse(runtime.restricted_browser_environment())
            system.platform = 'darwin'
            os.environ = {}
            runtime.launch_chromium(driver, channel='chrome')
            driver.chromium.launch.assert_called_once_with(channel='chrome')

    def test_antigravity_macos_sandbox_blocks_while_unsandboxed_allows(self):
        driver = Mock()
        with patch.object(runtime, 'os') as mock_os, patch.object(runtime, 'sys') as system, \
             patch.object(runtime, '_macos_mach_register_denied', return_value=False) as mach_denied:
            system.platform = 'darwin'
            mock_os.environ = {
                'ANTIGRAVITY_AGENT': '1',
                'SSL_CERT_FILE': '/var/folders/xx/T/exebox-cert-12345.crt',
            }
            for headless in (True, False):
                with self.assertRaises(runtime.BrowserLaunchBlocked):
                    runtime.launch_chromium(driver, headless=headless)
            driver.chromium.launch.assert_not_called()
            mach_denied.assert_not_called()

            # Stripping exebox CA vars still blocks when macOS Seatbelt denies mach-register.
            mock_os.environ = {'ANTIGRAVITY_AGENT': '1'}
            mach_denied.return_value = True
            with self.assertRaises(runtime.BrowserLaunchBlocked):
                runtime.launch_chromium(driver, headless=True)
            driver.chromium.launch.assert_not_called()

            # Unsandboxed Antigravity (BypassSandbox=true) allows launch.
            mach_denied.return_value = False
            self.assertFalse(runtime.restricted_browser_environment())
            runtime.launch_chromium(driver, channel='chrome', headless=True)
            driver.chromium.launch.assert_called_once_with(channel='chrome', headless=True)

            # Non-macOS or disabled ANTIGRAVITY_AGENT does not trigger the macOS Antigravity guard.
            system.platform = 'linux'
            mock_os.environ = {
                'ANTIGRAVITY_AGENT': '1',
                'REQUESTS_CA_BUNDLE': '/tmp/exebox-cert-999.crt',
            }
            self.assertFalse(runtime.restricted_browser_environment())

            system.platform = 'darwin'
            mock_os.environ = {
                'ANTIGRAVITY_AGENT': '0',
                'SSL_CERT_FILE': '/tmp/exebox-cert-999.crt',
            }
            self.assertFalse(runtime.restricted_browser_environment())

    @patch.object(runtime, 'restricted_browser_environment', lambda: True)
    def test_http_and_explicit_browser_recovery_are_distinct(self):
        with tempfile.TemporaryDirectory() as tmp, patch('playwright.async_api.async_playwright') as start:
            target = {'url': 'https://example.invalid/'}
            runner = Mock()
            with patch.object(capture, 'http_capture', side_effect=TimeoutError):
                result = capture.capture(Path(tmp), target, browser_run=runner)
            runner.assert_not_called()
            self.assertEqual([a['method'] for a in result['attempts']], ['GET'])
            self.assertIn('未启动', result['blocker'])
            self.assertFalse(result['access_ok'])
            attempt = asyncio.run(capture.browser_capture(Path(tmp), target['url'], True))
            start.assert_not_called()
            self.assertEqual(attempt['blocker'], result['blocker'])
            self.assertIsNone(attempt['retrieved_at'])
            with patch.object(capture, 'http_capture') as http:
                http.return_value = Mock(content=b'report', text='report', status_code=200,
                                         url=target['url'], ok=True)
                self.assertTrue(capture.capture(Path(tmp), target)['access_ok'])

    @patch.object(runtime, 'restricted_browser_environment', lambda: True)
    def test_local_render_stops_before_driver_and_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            source, out = Path(tmp) / 'source.html', Path(tmp) / 'out'
            source.write_text('<p>Test</p>')
            mark = {'selector': 'p', 'expected_text': 'Test'}
            plan = {'id': 'text', **mark, 'marks': [mark]}
            for tool, render, arguments in (
                (document_preview, document_preview.preview_documents, ([source], out)),
                (html_evidence, html_evidence.render_evidence, (source, [plan], out)),
            ):
                with self.subTest(tool=tool.__name__), patch.object(tool, 'sync_playwright') as start:
                    with self.assertRaises(runtime.BrowserLaunchBlocked):
                        render(*arguments)
                    start.assert_not_called()
                    self.assertFalse(out.exists())

    @patch.object(runtime, 'restricted_browser_environment', lambda: True)
    def test_browser_probes_do_not_start_fixtures(self):
        from src.website.tests import probe_handoff, probe_seatbelt
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'out'
            for probe, args in ((probe_handoff, []), (probe_seatbelt, ['--browser'])):
                with patch.object(sys, 'argv', ['probe', '--output', str(out), *args]), \
                     patch.object(probe, 'fixture') as fixture:
                    with self.assertRaises(runtime.BrowserLaunchBlocked):
                        probe.main()
                    fixture.assert_not_called()
                    self.assertFalse(out.exists())
