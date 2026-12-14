# -*- coding: utf-8 -*-

"""Tests of the OpenCV camera: capture settling and low light mode."""

import os
import unittest
from unittest import mock

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame  # noqa: E402

try:
    import numpy as np
    from pibooth.camera import opencv
except ImportError:  # OpenCV is optional
    opencv = None

from pibooth.camera import v4l2  # noqa: E402

DEVICE = '/dev/video0'
THRESHOLD = 50


class FakeCapture(object):

    """cv2.VideoCapture serving uniform grey frames, numbered in their first
    pixel if asked (which changes their brightness)."""

    def __init__(self, brightness, numbered=False):
        self.brightness = brightness
        self.numbered = numbered
        self.properties = {}
        self.reads = 0

    def set(self, prop, value):
        self.properties[prop] = value
        return True

    def get(self, prop):
        return self.properties.get(prop, 0)

    def read(self):
        self.reads += 1
        frame = np.full((72, 128, 3), self.brightness, dtype=np.uint8)
        if self.numbered:
            frame[0, 0] = min(self.reads, 255)
        return True, frame


class FakeWindow(object):

    def get_rect(self, absolute=False):
        return pygame.Rect(0, 0, 400, 240)

    def show_image(self, image):
        return None


@unittest.skipIf(opencv is None, "OpenCV is not installed")
class LowLightTest(unittest.TestCase):

    def setUp(self):
        patcher = mock.patch.object(v4l2, 'set_control')
        self.set_control = patcher.start()
        self.addCleanup(patcher.stop)
        delay = mock.patch.object(opencv, 'LOW_LIGHT_MEASURE_DELAY', 0)
        delay.start()
        self.addCleanup(delay.stop)

    def camera(self, brightness, threshold=THRESHOLD, device=DEVICE):
        cam = opencv.CvCamera(FakeCapture(brightness))
        cam.initialize(100, (1280, 720))
        with mock.patch.object(v4l2, 'find_opened_device', return_value=device):
            cam.set_controls(0, 0)
        cam.set_low_light_threshold(threshold)
        return cam

    def low_light_settings(self):
        return [call.args[2] for call in self.set_control.call_args_list
                if call.args[1] == v4l2.CID_EXPOSURE_DYNAMIC_FRAMERATE]

    def start_sequence(self, cam):
        cam.preview(FakeWindow())
        cam._get_preview_image()  # The countdown goes on

    def test_dark_scene_switches_low_light_on(self):
        self.start_sequence(self.camera(brightness=20))
        self.assertEqual(self.low_light_settings(), [0, 1])

    def test_bright_scene_keeps_low_light_off(self):
        self.start_sequence(self.camera(brightness=120))
        self.assertEqual(self.low_light_settings(), [0])

    def test_brightness_at_threshold_is_not_low_light(self):
        self.start_sequence(self.camera(brightness=THRESHOLD))
        self.assertEqual(self.low_light_settings(), [0])

    def test_brightness_just_under_threshold_is_low_light(self):
        self.start_sequence(self.camera(brightness=THRESHOLD - 1))
        self.assertEqual(self.low_light_settings(), [0, 1])

    def test_scene_measured_once_per_countdown(self):
        cam = self.camera(brightness=20)
        self.start_sequence(cam)
        cam._get_preview_image()
        cam._get_preview_image()
        self.assertEqual(self.low_light_settings(), [0, 1])

    def test_no_measure_before_the_delay(self):
        with mock.patch.object(opencv, 'LOW_LIGHT_MEASURE_DELAY', 60):
            self.start_sequence(self.camera(brightness=20))
        self.assertEqual(self.low_light_settings(), [0])

    def test_next_capture_of_a_sequence_keeps_the_decision(self):
        cam = self.camera(brightness=20)
        self.start_sequence(cam)
        cam._captures.append(('first capture', 'none'))
        cam.preview(FakeWindow())
        self.assertEqual(self.low_light_settings(), [0, 1])

    def test_new_sequence_measures_again(self):
        cam = self.camera(brightness=20)
        self.start_sequence(cam)
        cam._cam.brightness = 120  # Lights switched on in the room
        self.start_sequence(cam)
        self.assertEqual(self.low_light_settings(), [0, 1, 0])

    def test_disabled_threshold_touches_nothing(self):
        self.start_sequence(self.camera(brightness=20, threshold=0))
        self.assertEqual(self.low_light_settings(), [])

    def test_camera_without_v4l2_device_keeps_low_light_off(self):
        self.start_sequence(self.camera(brightness=20, device=None))
        self.assertEqual(self.low_light_settings(), [])

    def test_refused_setting_does_not_stop_the_preview(self):
        self.set_control.side_effect = OSError("Input/output error")
        cam = self.camera(brightness=20)
        self.start_sequence(cam)
        self.assertEqual(len(self.low_light_settings()), 2)

    def test_threshold_bounds(self):
        cam = self.camera(brightness=20, threshold=255)
        for invalid in (-1, 256):
            with self.assertRaises(ValueError):
                cam.set_low_light_threshold(invalid)


@unittest.skipIf(opencv is None, "OpenCV is not installed")
class CaptureSettleTest(unittest.TestCase):

    def test_capture_keeps_a_frame_read_after_the_settle_time(self):
        cam = opencv.CvCamera(FakeCapture(100, numbered=True))
        cam.initialize(100, (1280, 720))
        with mock.patch.object(opencv, 'CAPTURE_SETTLE_TIME', 0.05, create=True), \
                mock.patch.object(opencv.time, 'sleep'):
            cam.capture()
        frame, _effect = cam._captures[0]
        self.assertGreater(frame[0, 0, 0], 1, "the first frame of the capture mode was kept")

    def test_capture_without_settle_time_keeps_the_first_frame(self):
        cam = opencv.CvCamera(FakeCapture(100, numbered=True))
        cam.initialize(100, (1280, 720))
        with mock.patch.object(opencv, 'CAPTURE_SETTLE_TIME', 0), \
                mock.patch.object(opencv.time, 'sleep'):
            cam.capture()
        frame, _effect = cam._captures[0]
        self.assertEqual(frame[0, 0, 0], 1)


if __name__ == '__main__':
    unittest.main()
