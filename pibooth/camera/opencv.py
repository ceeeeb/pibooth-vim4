# -*- coding: utf-8 -*-

import time
import pygame
try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None  # OpenCV is optional
from PIL import Image
from pibooth.pictures import sizing
from pibooth.utils import PoolingTimer, LOGGER
from pibooth.language import get_translated_text
from pibooth.camera.base import BaseCamera
from pibooth.camera import v4l2


def get_cv_camera_proxy(port=None):
    """Return camera proxy if an OpenCV compatible camera is found
    else return None.

    :param port: look on given port number
    :type port: int
    """
    if not cv2:
        return None  # OpenCV is not installed

    if port is not None:
        if not isinstance(port, int):
            raise TypeError("Invalid OpenCV camera port '{}'".format(type(port)))
        camera = cv2.VideoCapture(port)
        if camera.isOpened():
            return camera
    else:
        for i in range(3):  # Test 3 first ports
            camera = cv2.VideoCapture(i)
            if camera.isOpened():
                return camera

    return None


# Smallest length of the longer side of a decoded preview frame: the JPEG
# frames of the stream are decoded at the coarsest scale (1/2, 1/4 or 1/8) that
# keeps it, decoding them whole would slow the preview down to a few frames/s
PREVIEW_MIN_SIZE = 1000

JPEG_SCALES = ((8, 'IMREAD_REDUCED_COLOR_8'), (4, 'IMREAD_REDUCED_COLOR_4'), (2, 'IMREAD_REDUCED_COLOR_2'))

# Frames that may wait in the driver queue when the capture starts, taken
# before the photo was announced
QUEUED_FRAMES = 2

# Seconds of countdown before the scene brightness is measured, once the lamps
# lit at the start of the sequence have been taken into account
LOW_LIGHT_MEASURE_DELAY = 1


class CvCamera(BaseCamera):

    """OpenCV camera management.
    """

    IMAGE_EFFECTS = [u'none',
                     u'blur',
                     u'contour',
                     u'detail',
                     u'edge_enhance',
                     u'edge_enhance_more',
                     u'emboss',
                     u'find_edges',
                     u'smooth',
                     u'smooth_more',
                     u'sharpen']

    def __init__(self, camera_proxy):
        super(CvCamera, self).__init__(camera_proxy)
        self._overlay_alpha = 255
        self._preview_decoding = None
        self._device = None
        self._low_light_threshold = 0
        self._low_light_measure_at = None

    def _specific_initialization(self):
        """Camera initialization.
        """
        # UVC cameras only reach their full resolution with a compressed stream,
        # the raw YUYV one is capped by the USB bandwidth
        self._cam.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))

        # The smaller modes of UVC cameras are crops of the sensor, the preview
        # would not show what the capture takes: stream at the capture
        # resolution, with the frames left compressed to choose their decoding
        self._cam.set(cv2.CAP_PROP_FRAME_WIDTH, self.resolution[0])
        self._cam.set(cv2.CAP_PROP_FRAME_HEIGHT, self.resolution[1])
        width = int(self._cam.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(self._cam.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if (width, height) != tuple(self.resolution):
            LOGGER.warning("Camera can not capture at %sx%s, falling back to %sx%s",
                           self.resolution[0], self.resolution[1], width, height)
        self._cam.set(cv2.CAP_PROP_CONVERT_RGB, 0)

        scale, self._preview_decoding = 1, cv2.IMREAD_COLOR
        for reduction, flag in JPEG_SCALES:
            if max(width, height) // reduction >= PREVIEW_MIN_SIZE:
                scale, self._preview_decoding = reduction, getattr(cv2, flag)
                break
        LOGGER.info("Camera streams at %sx%s, preview decoded at 1/%s", width, height, scale)
        self._cam.set(cv2.CAP_PROP_ISO_SPEED, self.preview_iso)

    def _read_frame(self, decoding=None):
        """Read the next frame of the stream, decoded with the given OpenCV
        imread flag (full scale by default).
        """
        ret, frame = self._cam.read()
        if not ret:
            raise IOError("Can not read camera frame")
        if frame.ndim == 3:
            return frame  # Decoded by a backend which does not keep the JPEG
        image = cv2.imdecode(frame, cv2.IMREAD_COLOR if decoding is None else decoding)
        if image is None:
            raise IOError("Can not decode camera frame")
        return image

    def set_controls(self, focus, mains_hz):
        """Set the focus and the mains frequency through V4L2, as OpenCV does
        not expose the latter. UVC cameras forget them when unplugged.
        """
        device = v4l2.find_opened_device()
        self._device = device
        if not device:
            super(CvCamera, self).set_controls(focus, mains_hz)
            return

        controls = []
        if mains_hz in v4l2.POWER_LINE_MENU:
            controls.append(('mains frequency', v4l2.CID_POWER_LINE_FREQUENCY, v4l2.POWER_LINE_MENU[mains_hz]))
        elif mains_hz:
            LOGGER.warning("Invalid mains frequency %s Hz (should be 50 or 60), camera setting kept", mains_hz)
        if focus:
            # The autofocus must be off before the focus position can be set
            controls.append(('autofocus', v4l2.CID_FOCUS_AUTO, 0))
            controls.append(('focus', v4l2.CID_FOCUS_ABSOLUTE, focus))

        for name, control_id, value in controls:
            try:
                v4l2.set_control(device, control_id, value)
            except OSError as ex:
                LOGGER.warning("Camera %s refuses the %s setting: %s", device, name, ex)
        LOGGER.info("Camera %s: focus %s, mains %s", device,
                    focus or 'auto', "{} Hz".format(mains_hz) if mains_hz else 'unchanged')

    def set_low_light_threshold(self, threshold):
        """Under this mean brightness (0-255) of the preview, let the camera
        lengthen its exposure beyond the frame period (V4L2 dynamic frame rate).
        It is decided at the start of each capture sequence, as the room light
        changes during an event and a bright scene would be overexposed.
        """
        if not 0 <= threshold <= 255:
            raise ValueError("Invalid low light threshold {} (should be between 0 and 255)".format(threshold))
        if threshold and not self._device:
            LOGGER.warning("Low light mode needs a V4L2 camera, disabled")
            return
        self._low_light_threshold = threshold

    def _set_low_light(self, enabled):
        try:
            v4l2.set_control(self._device, v4l2.CID_EXPOSURE_DYNAMIC_FRAMERATE, int(enabled))
        except OSError as ex:
            LOGGER.warning("Camera %s refuses the low light setting: %s", self._device, ex)

    def _adapt_to_light(self, frame):
        """Switch the low light mode on if the scene is too dark."""
        brightness = float(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).mean())
        low_light = brightness < self._low_light_threshold
        LOGGER.info("Scene brightness %.0f (threshold %s): low light mode %s",
                    brightness, self._low_light_threshold, 'on' if low_light else 'off')
        if low_light:
            self._set_low_light(True)

    def _show_overlay(self, text, alpha):
        """Add an image as an overlay.
        """
        if self._window:  # No window means no preview displayed
            rect = self.get_rect()
            self._overlay_alpha = alpha
            pil_image = self.build_overlay((rect.width, rect.height), str(text), 255)
            # Remove alpha from overlay
            self._overlay = cv2.cvtColor(np.array(pil_image), cv2.COLOR_RGBA2RGB)

    def _rotate_image(self, image, rotation):
        """Rotate an OpenCV image, same direction than RpiCamera.
        """
        if rotation == 90:
            image = cv2.transpose(image)
            return cv2.flip(image, 1)
        elif rotation == 180:
            return cv2.flip(image, -1)
        elif rotation == 270:
            image = cv2.transpose(image)
            return cv2.flip(image, 0)
        return image

    def _get_preview_image(self):
        """Capture a new preview image.
        """
        rect = self.get_rect()

        image = self._read_frame(self._preview_decoding)
        if self._low_light_measure_at is not None and time.monotonic() >= self._low_light_measure_at:
            self._low_light_measure_at = None
            self._adapt_to_light(image)
        image = self._rotate_image(image, self.preview_rotation)

        image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
        # Crop to keep aspect ratio of the resolution
        height, width = image.shape[:2]
        cropped = sizing.new_size_by_croping_ratio((width, height), self.resolution)
        image = image[cropped[1]:cropped[3], cropped[0]:cropped[2]]
        # Resize to fit the available space in the window
        height, width = image.shape[:2]
        size = sizing.new_size_keep_aspect_ratio((width, height), (rect.width, rect.height), 'outer')
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)

        if self.preview_flip:
            image = cv2.flip(image, 1)

        if self._overlay is not None:
            if self._overlay.shape != image.shape:
                # Previous operations may create a size with one pixel gap
                self._overlay = cv2.resize(self._overlay, (image.shape[1], image.shape[0]))
            image = cv2.addWeighted(image, 1, self._overlay, self._overlay_alpha / 255., 0)
        return Image.fromarray(image)

    def _post_process_capture(self, capture_data):
        """Rework capture data.

        :param capture_data: couple (frame, effect)
        :type capture_data: tuple
        """
        frame, effect = capture_data

        image = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        # Crop to keep aspect ratio of the resolution
        height, width = image.shape[:2]
        cropped = sizing.new_size_by_croping_ratio((width, height), self.resolution)
        image = image[cropped[1]:cropped[3], cropped[0]:cropped[2]]
        # Resize to fit the resolution
        height, width = image.shape[:2]
        size = sizing.new_size_keep_aspect_ratio((width, height), self.resolution, 'outer')
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)

        if self.capture_flip:
            image = cv2.flip(image, 1)

        if effect != 'none':
            LOGGER.warning("Effect with OpenCV camera is not implemented")

        return Image.fromarray(image)

    def preview(self, window, flip=True):
        """Setup the preview.
        """
        self._window = window
        self.preview_flip = flip
        if self._low_light_threshold and not self._captures:
            # New sequence: measure the scene as the camera sees it by default
            self._set_low_light(False)
            self._low_light_measure_at = time.monotonic() + LOW_LIGHT_MEASURE_DELAY
        self._window.show_image(self._get_preview_image())

    def preview_countdown(self, timeout, alpha=80):
        """Show a countdown of `timeout` seconds on the preview.
        Returns when the countdown is finished.
        """
        timeout = int(timeout)
        if timeout < 1:
            raise ValueError("Start time shall be greater than 0")

        timer = PoolingTimer(timeout)
        while not timer.is_timeout():
            remaining = int(timer.remaining() + 1)
            if self._overlay is None or remaining != timeout:
                # Rebluid overlay only if remaining number has changed
                self._show_overlay(str(remaining), alpha)
                timeout = remaining

            updated_rect = self._window.show_image(self._get_preview_image())
            pygame.event.pump()
            if updated_rect:
                pygame.display.update(updated_rect)

        self._show_overlay(get_translated_text('smile'), alpha)
        self._window.show_image(self._get_preview_image())

    def preview_wait(self, timeout, alpha=80):
        """Wait the given time.
        """
        timeout = int(timeout)
        if timeout < 1:
            raise ValueError("Start time shall be greater than 0")

        timer = PoolingTimer(timeout)
        while not timer.is_timeout():
            updated_rect = self._window.show_image(self._get_preview_image())
            pygame.event.pump()
            if updated_rect:
                pygame.display.update(updated_rect)

        self._show_overlay(get_translated_text('smile'), alpha)
        self._window.show_image(self._get_preview_image())

    def stop_preview(self):
        """Stop the preview.
        """
        self._hide_overlay()
        self._window = None

    def capture(self, effect=None):
        """Capture a new picture.
        """
        effect = str(effect).lower()
        if effect not in self.IMAGE_EFFECTS:
            raise ValueError("Invalid capture effect '{}' (choose among {})".format(effect, self.IMAGE_EFFECTS))

        if self.capture_iso != self.preview_iso:
            self._cam.set(cv2.CAP_PROP_ISO_SPEED, self.capture_iso)

        for _ in range(QUEUED_FRAMES):
            self._cam.grab()
        image = self._rotate_image(self._read_frame(), self.capture_rotation)

        if self.capture_iso != self.preview_iso:
            self._cam.set(cv2.CAP_PROP_ISO_SPEED, self.preview_iso)

        self._captures.append((image, effect))
        time.sleep(0.5)  # To let time to see "Smile"

        self._hide_overlay()  # If stop_preview() has not been called

    def quit(self):
        """Close the camera driver, it's definitive.
        """
        if self._cam:
            self._cam.release()
