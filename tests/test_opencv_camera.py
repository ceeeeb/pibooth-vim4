# -*- coding: utf-8 -*-

"""Tests of the OpenCV camera: stream, preview decoding and low light mode."""

import os
import unittest
from unittest import mock

os.environ.setdefault('SDL_VIDEODRIVER', 'dummy')

import pygame  # noqa: E402

try:
    import cv2
    import numpy as np
    from pibooth.camera import opencv
except ImportError:  # OpenCV is optional
    opencv = None

from pibooth.camera import v4l2  # noqa: E402

DEVICE = '/dev/video0'
THRESHOLD = 50


class FakeCapture(object):

    """cv2.VideoCapture serving uniform grey frames of the size set, left
    compressed in JPEG when asked if the backend can (as the V4L2 one)."""

    def __init__(self, brightness, keeps_jpeg=True):
        self.brightness = brightness
        self.keeps_jpeg = keeps_jpeg
        self.properties = {}
        self.settings = []
        self.grabs = 0

    def set(self, prop, value):
        self.properties[prop] = value
        self.settings.append(prop)
        return True

    def get(self, prop):
        return self.properties.get(prop, 0)

    def grab(self):
        self.grabs += 1
        return True

    def read(self):
        width = int(self.properties.get(cv2.CAP_PROP_FRAME_WIDTH, 128))
        height = int(self.properties.get(cv2.CAP_PROP_FRAME_HEIGHT, 72))
        frame = np.full((height, width, 3), self.brightness, dtype=np.uint8)
        if self.keeps_jpeg and self.properties.get(cv2.CAP_PROP_CONVERT_RGB) == 0:
            return True, cv2.imencode('.jpg', frame)[1].reshape(1, -1)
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
class StreamTest(unittest.TestCase):

    def camera(self, resolution, capture=None):
        cam = opencv.CvCamera(capture or FakeCapture(100))
        cam.initialize(100, resolution)
        return cam

    def preview_frame(self, cam):
        return cam._read_frame(cam._preview_decoding)

    def capture_frame(self, cam):
        with mock.patch.object(opencv.time, 'sleep'):
            cam.capture()
        return cam._captures[-1][0]

    def test_stream_runs_at_the_capture_resolution(self):
        cam = self.camera((4000, 2000))
        self.assertEqual(cam._cam.get(cv2.CAP_PROP_FRAME_WIDTH), 4000)
        self.assertEqual(cam._cam.get(cv2.CAP_PROP_FRAME_HEIGHT), 2000)

    def test_capture_keeps_the_mode_of_the_preview(self):
        """The smaller modes are sensor crops: a mode switch would capture
        another field than the one shown."""
        cam = self.camera((4000, 2000))
        settings = len(cam._cam.settings)
        self.capture_frame(cam)
        modes = [prop for prop in cam._cam.settings[settings:]
                 if prop in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT)]
        self.assertEqual(modes, [])

    def test_preview_decoded_at_reduced_scale_capture_at_full_scale(self):
        cam = self.camera((4000, 2000))
        self.assertEqual(self.preview_frame(cam).shape, (500, 1000, 3))
        self.assertEqual(self.capture_frame(cam).shape, (2000, 4000, 3))

    def test_preview_scale_keeps_the_minimum_size(self):
        self.assertEqual(self.preview_frame(self.camera((2000, 1000))).shape, (500, 1000, 3))

    def test_preview_under_the_minimum_size_is_decoded_whole(self):
        self.assertEqual(self.preview_frame(self.camera((1998, 999))).shape, (999, 1998, 3))

    def test_portrait_stream_scaled_on_its_longer_side(self):
        self.assertEqual(self.preview_frame(self.camera((2000, 4000))).shape, (1000, 500, 3))

    def test_capture_skips_the_queued_frames(self):
        cam = self.camera((1280, 720))
        self.capture_frame(cam)
        self.assertEqual(cam._cam.grabs, opencv.QUEUED_FRAMES)

    def test_backend_decoding_frames_itself_still_works(self):
        cam = self.camera((4000, 2000), FakeCapture(100, keeps_jpeg=False))
        self.assertEqual(self.preview_frame(cam).shape, (2000, 4000, 3))
        self.assertEqual(self.capture_frame(cam).shape, (2000, 4000, 3))

    def test_undecodable_frame_raises(self):
        cam = self.camera((1280, 720))
        cam._cam.read = lambda: (True, np.zeros((1, 16), dtype=np.uint8))
        with self.assertRaises(IOError):
            self.preview_frame(cam)

    def test_failed_read_raises(self):
        cam = self.camera((1280, 720))
        cam._cam.read = lambda: (False, None)
        with self.assertRaises(IOError):
            self.preview_frame(cam)


if __name__ == '__main__':
    unittest.main()
