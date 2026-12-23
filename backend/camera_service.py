"""Standalone camera worker. Run with --dry-run to test without a server."""
import argparse
import logging
import math
import os
import tempfile
import time
from uuid import uuid4

import cv2
import httpx
from startup_status import record_poll


def capture_burst(index, width, height, frames, quality):
    backends = [cv2.CAP_DSHOW, cv2.CAP_ANY] if os.name == 'nt' else [cv2.CAP_ANY]
    for backend in backends:
        camera = cv2.VideoCapture()
        try:
            if not camera.open(index, backend):
                continue
            camera.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            camera.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            best, score = None, -1
            for _ in range(frames):
                ok, frame = camera.read()
                if not ok or frame is None or not frame.size:
                    continue
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                sharpness = cv2.Laplacian(gray, cv2.CV_64F).var()
                if sharpness > score:
                    best, score = frame, sharpness
            if best is not None:
                ok, data = cv2.imencode('.jpg', best, [cv2.IMWRITE_JPEG_QUALITY, quality])
                if ok:
                    return data.tobytes(), best.shape[1], best.shape[0], score
        except cv2.error:
            logging.warning('OpenCV failed on backend %s', backend)
        finally:
            camera.release()
    raise RuntimeError('No readable webcam frame')


def serve(client, options, interval):
    command = jpeg = None
    delay = 1
    while True:
        try:
            if command is not None and time.monotonic() >= deadline:
                command = jpeg = None
            if command is None:
                started = time.monotonic()
                response = client.post('capture-commands/claim-next/')
                response.raise_for_status()
                if response.status_code == 204:
                    record_poll('idle')
                    delay = 1
                    time.sleep(interval)
                    continue
                command = response.json()['command_id']
                deadline = started + 300  # Server's five-minute lease.
                logging.info('Claimed %s', command)
            if jpeg is None:
                jpeg, width, height, score = capture_burst(*options)
                logging.info('%dx%d sharpness=%.2f bytes=%d', width, height, score, len(jpeg))
            response = client.post('capture/', data={'command_id': command},
                                   files={'image': ('board.jpg', jpeg, 'image/jpeg')})
            if response.status_code in (400, 404, 409, 413):
                logging.warning('Upload rejected: HTTP %d; dropping local frame', response.status_code)
            else:
                response.raise_for_status()
                logging.info('Uploaded %s', command)
            command = jpeg = None
            delay = 1
            time.sleep(interval)
        except Exception as exc:
            # Keep the same JPEG on uncertain delivery. Never log headers or response bodies.
            reason = f'HTTP {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            record_poll(reason)
            logging.warning('%s during %s; retry in %ds', reason,
                            'claim' if command is None else 'capture/upload', delay)
            time.sleep(delay)
            delay = min(30, delay * 2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    try:
        index = int(os.getenv('CAMERA_INDEX', '0'))
        width = int(os.getenv('CAMERA_WIDTH', '1280'))
        height = int(os.getenv('CAMERA_HEIGHT', '720'))
        frames = int(os.getenv('BURST_FRAMES', '5'))
        quality = int(os.getenv('JPEG_QUALITY', '92'))
        interval = float(os.getenv('POLL_INTERVAL_SECONDS', '1.0'))
    except ValueError:
        parser.error('Invalid numeric camera setting')
    if (index < 0 or min(width, height, frames, quality) < 1 or quality > 100
            or not math.isfinite(interval) or interval <= 0):
        parser.error('Invalid camera dimensions, index, burst, JPEG quality or polling interval')
    options = index, width, height, frames, quality
    if args.dry_run:
        try:
            jpeg, w, h, score = capture_burst(*options)
            with tempfile.NamedTemporaryFile(prefix='smartboard-', suffix='.jpg', delete=False) as out:
                out.write(jpeg)
            print(f'{w}x{h} sharpness={score:.2f} bytes={len(jpeg)} path={out.name}')
        except (RuntimeError, OSError, cv2.error):
            parser.exit(1, 'Camera capture or temporary JPEG write failed.\n')
        return

    base = os.getenv('SERVER_BASE_URL', '').rstrip('/')
    token = os.getenv('DEVICE_TOKEN', '').strip()
    if not base.startswith(('http://', 'https://')) or not token:
        parser.error('Set SERVER_BASE_URL and DEVICE_TOKEN')
    headers = {'Authorization': f'Token {token}', 'X-Camera-Id': uuid4().hex}
    with httpx.Client(base_url=base + '/api/device/', headers=headers, timeout=15,
                      trust_env=False) as client:
        serve(client, options, interval)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
