# -*- coding: utf-8 -*-

"""Tests of the nmcli helpers shared by the Wi-Fi portal and settings screen."""

import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'install', 'files'))

import wifi_client  # noqa: E402


def completed(stdout='', returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr='')


class RejectReasonTest(unittest.TestCase):

    def test_valid_credentials(self):
        self.assertIsNone(wifi_client.reject_reason('Maison', 'secret123'))

    def test_open_network_needs_no_password(self):
        self.assertIsNone(wifi_client.reject_reason('Gare', ''))

    def test_empty_ssid(self):
        self.assertIsNotNone(wifi_client.reject_reason('', 'secret123'))

    def test_leading_dash_read_as_an_option_by_nmcli(self):
        self.assertIsNotNone(wifi_client.reject_reason('-x', 'secret123'))
        self.assertIsNotNone(wifi_client.reject_reason('Maison', '--help'))

    def test_ssid_length_limit(self):
        self.assertIsNone(wifi_client.reject_reason('a' * 32, ''))
        self.assertIsNotNone(wifi_client.reject_reason('a' * 33, ''))
        self.assertIsNotNone(wifi_client.reject_reason('é' * 17, ''))  # 34 bytes

    def test_password_length_limit(self):
        self.assertIsNone(wifi_client.reject_reason('Maison', 'p' * 63))
        self.assertIsNotNone(wifi_client.reject_reason('Maison', 'p' * 64))

    def test_control_characters(self):
        self.assertIsNotNone(wifi_client.reject_reason('Mai\nson', ''))
        self.assertIsNotNone(wifi_client.reject_reason('Maison', 'se\0cret'))


class ConnectTest(unittest.TestCase):

    @mock.patch.object(wifi_client.subprocess, 'run', return_value=completed('ok'))
    def test_connects_the_client_interface_only(self, run):
        self.assertEqual(wifi_client.connect('Maison', 'secret123'), (True, 'ok'))
        self.assertEqual(run.call_args.args[0],
                         ['sudo', 'nmcli', 'device', 'wifi', 'connect', 'Maison',
                          'ifname', 'wlan0', 'password', 'secret123'])

    @mock.patch.object(wifi_client.subprocess, 'run', return_value=completed())
    def test_without_password_reuses_the_saved_profile(self, run):
        wifi_client.connect('Maison', '')
        self.assertNotIn('password', run.call_args.args[0])

    @mock.patch.object(wifi_client.subprocess, 'run')
    def test_rejected_credentials_run_nothing(self, run):
        ok, _reason = wifi_client.connect('-Maison', 'secret123')
        self.assertFalse(ok)
        run.assert_not_called()

    @mock.patch.object(wifi_client.subprocess, 'run', return_value=completed('Secrets were required', 4))
    def test_failure_reported(self, run):
        self.assertEqual(wifi_client.connect('Maison', 'faux'), (False, 'Secrets were required'))


class ScanTest(unittest.TestCase):

    def setUp(self):
        sleep = mock.patch.object(wifi_client.time, 'sleep')
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    @mock.patch.object(wifi_client.subprocess, 'run')
    def test_networks_sorted_by_signal_without_duplicates(self, run):
        run.side_effect = [completed(), completed('Voisin:40\nMaison:80\n:90\nMaison:30\nBox:x\n')]
        self.assertEqual(wifi_client.scan_networks(), ([('Maison', 80), ('Voisin', 40)], None))

    @mock.patch.object(wifi_client.subprocess, 'run')
    def test_waits_for_the_scan_before_listing(self, run):
        run.side_effect = [completed(), completed('Maison:80\n')]
        wifi_client.scan_networks()
        self.sleep.assert_called_once_with(wifi_client.SCAN_SECONDS)

    @mock.patch.object(wifi_client.subprocess, 'run')
    def test_refused_scan_reported_with_the_known_networks(self, run):
        refused = subprocess.CompletedProcess([], 1, stdout='', stderr='Error: scan request failed: not authorized.\n')
        run.side_effect = [refused, completed('Maison:80\n')]
        self.assertEqual(wifi_client.scan_networks(),
                         ([('Maison', 80)], 'Error: scan request failed: not authorized.'))
        self.sleep.assert_not_called()


class CurrentNetworkTest(unittest.TestCase):

    @mock.patch.object(wifi_client.subprocess, 'run', return_value=completed('wifiduvoisin\n'))
    def test_connection_of_the_client_interface_not_the_hotspot(self, run):
        self.assertEqual(wifi_client.current_network(), 'wifiduvoisin')
        self.assertIn('wlan0', run.call_args.args[0])

    @mock.patch.object(wifi_client.subprocess, 'run', return_value=completed('\n'))
    def test_not_connected(self, run):
        self.assertIsNone(wifi_client.current_network())

    @mock.patch.object(wifi_client.subprocess, 'run', side_effect=FileNotFoundError('nmcli'))
    def test_without_nmcli(self, run):
        self.assertIsNone(wifi_client.current_network())


if __name__ == '__main__':
    unittest.main()
