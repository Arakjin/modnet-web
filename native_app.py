#!/usr/bin/env python3
import json
import os
import time
import shutil
import socketserver
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import quote

# Qt WebEngine reads Chromium flags during module initialization.
DEFAULT_CHROMIUM_FLAGS = " ".join([
    "--enable-unsafe-webgpu",
    "--enable-webgpu-developer-features",
    "--ignore-gpu-blocklist",
    "--autoplay-policy=no-user-gesture-required",
])
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", DEFAULT_CHROMIUM_FLAGS)
os.environ.setdefault("QT_XCB_GL_INTEGRATION", "xcb_egl")

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QImage
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


ROOT_DIR = Path(__file__).resolve().parent
Gst.init(None)


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


def link_chain(*elements: Gst.Element) -> None:
    for left, right in zip(elements, elements[1:]):
        if not left.link(right):
            left_name = left.get_name() if left is not None else "<none>"
            right_name = right.get_name() if right is not None else "<none>"
            raise RuntimeError(f"Failed to link {left_name} -> {right_name}")


def find_model(root: Path) -> Path:
    explicit = os.environ.get("MODEL_FILE")
    if explicit:
        candidate = Path(explicit)
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"MODEL_FILE does not exist: {candidate}")

    for name in ("modnet.onnx", "model.onnx", "modnet-webcam-portrait-matting.onnx"):
        candidate = root / name
        if candidate.is_file():
            return candidate

    raise FileNotFoundError(
        "Model file not found. Expected modnet.onnx, model.onnx, or modnet-webcam-portrait-matting.onnx"
    )


def ensure_loopback_device(video_nr: int, card_label: str) -> Path:
    device = Path(f"/dev/video{video_nr}")
    if device.exists():
        return device

    cmd = [
        "modprobe",
        "v4l2loopback",
        f"video_nr={video_nr}",
        f"card_label={card_label}",
        "exclusive_caps=1",
    ]
    try:
        subprocess.run(cmd, check=True)
    except PermissionError:
        if shutil.which("sudo") is None:
            raise
        subprocess.run(["sudo", *cmd], check=True)
    except subprocess.CalledProcessError:
        if shutil.which("sudo") is None:
            raise
        subprocess.run(["sudo", *cmd], check=True)

    if not device.exists():
        raise FileNotFoundError(f"Failed to create {device}")
    return device


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format: str, *_args) -> None:
        return


class ThreadingHTTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True


class LocalServer:
    def __init__(self, root: Path) -> None:
        handler = partial(QuietHandler, directory=str(root))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def port(self) -> int:
        return int(self.httpd.server_address[1])

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=1)


class NativeBridge(QObject):
    statusChanged = Signal(str)
    camerasChanged = Signal(list, str)
    activeCameraChanged = Signal(str, str)
    perfReported = Signal(str)

    @Slot(str)
    def reportStatus(self, message: str) -> None:
        self.statusChanged.emit(message)

    @Slot(str, str)
    def reportCameraList(self, cameras_json: str, selected_device_id: str) -> None:
        try:
            cameras = json.loads(cameras_json)
        except json.JSONDecodeError:
            cameras = []
        self.camerasChanged.emit(cameras, selected_device_id)

    @Slot(str, str)
    def reportActiveCamera(self, device_id: str, label: str) -> None:
        self.activeCameraChanged.emit(device_id, label)

    @Slot(str)
    def reportPerf(self, message: str) -> None:
        self.perfReported.emit(message)


class FramePublisher:
    def __init__(self, width: int, height: int, fps: int, video_device: str) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self.video_device = video_device
        self.frame_duration = Gst.util_uint64_scale_int(1, Gst.SECOND, fps)
        self.frame_count = 0

        self.pipeline = Gst.Pipeline.new("modnet-native-pipeline")
        self.appsrc = Gst.ElementFactory.make("appsrc", "src")
        self.pre_convert = Gst.ElementFactory.make("videoconvert", "pre_convert")
        self.tee = Gst.ElementFactory.make("tee", "tee")

        self.v4l2_queue = Gst.ElementFactory.make("queue", "v4l2_queue")
        self.v4l2_convert = Gst.ElementFactory.make("videoconvert", "v4l2_convert")
        self.v4l2_caps = Gst.ElementFactory.make("capsfilter", "v4l2_caps")
        self.v4l2_sink = Gst.ElementFactory.make("v4l2sink", "v4l2_sink")

        self.pipewire_queue = Gst.ElementFactory.make("queue", "pipewire_queue")
        self.pipewire_convert = Gst.ElementFactory.make("videoconvert", "pipewire_convert")
        self.pipewire_sink = Gst.ElementFactory.make("pipewiresink", "pipewire_sink")

        elements = [
            self.appsrc,
            self.pre_convert,
            self.tee,
            self.v4l2_queue,
            self.v4l2_convert,
            self.v4l2_caps,
            self.v4l2_sink,
            self.pipewire_queue,
            self.pipewire_convert,
            self.pipewire_sink,
        ]
        if any(element is None for element in elements):
            missing = [name for name, element in zip(
                [
                    "appsrc",
                    "videoconvert",
                    "tee",
                    "queue(v4l2)",
                    "videoconvert(v4l2)",
                    "capsfilter(v4l2)",
                    "v4l2sink",
                    "queue(pipewire)",
                    "videoconvert(pipewire)",
                    "pipewiresink",
                ],
                elements,
            ) if element is None]
            raise RuntimeError(f"Missing GStreamer elements: {', '.join(missing)}")

        for element in elements:
            self.pipeline.add(element)

        self.appsrc.set_property(
            "caps",
            Gst.Caps.from_string(
                f"video/x-raw,format=RGBA,width={width},height={height},framerate={fps}/1"
            ),
        )
        self.appsrc.set_property("is-live", True)
        self.appsrc.set_property("format", Gst.Format.TIME)
        self.appsrc.set_property("block", False)
        self.appsrc.set_property("do-timestamp", True)
        self.appsrc.set_property("max-buffers", 2)
        self.appsrc.set_property("leaky-type", 2)

        self.v4l2_caps.set_property(
            "caps",
            Gst.Caps.from_string(
                f"video/x-raw,format=YUY2,width={width},height={height},framerate={fps}/1"
            ),
        )
        self.v4l2_sink.set_property("device", video_device)
        self.v4l2_sink.set_property("sync", False)

        self.pipewire_sink.set_property("mode", 2)
        self.pipewire_sink.set_property("sync", False)
        self.pipewire_sink.set_property("client-name", "modnet-native-app")
        stream_props = Gst.Structure.new_empty("props")
        stream_props.set_value("media.class", "Video/Source")
        stream_props.set_value("node.name", "modnet-virtual-camera")
        stream_props.set_value("node.description", "MODNet Virtual Camera")
        self.pipewire_sink.set_property("stream-properties", stream_props)

        link_chain(self.appsrc, self.pre_convert, self.tee)
        link_chain(self.v4l2_queue, self.v4l2_convert, self.v4l2_caps, self.v4l2_sink)
        link_chain(self.pipewire_queue, self.pipewire_convert, self.pipewire_sink)

        self._link_branch(self.tee, self.v4l2_queue)
        self._link_branch(self.tee, self.pipewire_queue)

        self.pipeline.set_state(Gst.State.PLAYING)

    @staticmethod
    def _link_branch(tee: Gst.Element, queue: Gst.Element) -> None:
        tee_pad = tee.request_pad_simple("src_%u")
        queue_pad = queue.get_static_pad("sink")
        if tee_pad is None or queue_pad is None or tee_pad.link(queue_pad) != Gst.PadLinkReturn.OK:
            raise RuntimeError("Failed to request tee pad")

    def push_image(self, image: QImage) -> None:
        if image.isNull():
            return
        frame = image.convertToFormat(QImage.Format.Format_RGBA8888)
        if frame.width() != self.width or frame.height() != self.height:
            frame = frame.scaled(self.width, self.height)

        buffer = Gst.Buffer.new_allocate(None, frame.sizeInBytes(), None)
        frame_bytes = bytes(frame.bits()[: frame.sizeInBytes()])
        buffer.fill(0, frame_bytes)
        buffer.pts = self.frame_count * self.frame_duration
        buffer.duration = self.frame_duration
        self.frame_count += 1
        self.appsrc.emit("push-buffer", buffer)

    def stop(self) -> None:
        self.appsrc.emit("end-of-stream")
        self.pipeline.set_state(Gst.State.NULL)


class MainWindow(QMainWindow):
    def __init__(self, page_url: str, width: int, height: int, fps: int, video_device: str) -> None:
        super().__init__()
        self.setWindowTitle("MODNet Native Camera")
        self.resize(width + 80, height + 140)

        self.bridge = NativeBridge()
        self.publisher = FramePublisher(width, height, fps, video_device)

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        controls = QHBoxLayout()
        self.camera_label = QLabel("Camera")
        self.camera_combo = QComboBox()
        self.camera_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.refresh_button = QPushButton("Refresh")
        self.status_label = QLabel("Loading...")
        self.status_label.setWordWrap(True)
        self.output_label = QLabel(f"Output: {video_device} and PipeWire node modnet-virtual-camera")

        controls.addWidget(self.camera_label)
        controls.addWidget(self.camera_combo, 1)
        controls.addWidget(self.refresh_button)
        layout.addLayout(controls)
        layout.addWidget(self.output_label)
        layout.addWidget(self.status_label)

        self.view = QWebEngineView()
        self.view.setMinimumSize(width, height)
        self.view.setMaximumHeight(height)
        layout.addWidget(self.view, 1)

        self.channel = QWebChannel(self.view.page())
        self.channel.registerObject("nativeBridge", self.bridge)
        self.view.page().setWebChannel(self.channel)

        self._connect_permissions()
        self.bridge.statusChanged.connect(self.status_label.setText)
        self.bridge.camerasChanged.connect(self.on_cameras_changed)
        self.bridge.activeCameraChanged.connect(self.on_active_camera_changed)
        self.bridge.perfReported.connect(self.on_perf_reported)
        self.camera_combo.currentIndexChanged.connect(self.on_camera_selected)
        self.refresh_button.clicked.connect(self.refresh_cameras)

        reload_action = QAction("Reload", self)
        reload_action.triggered.connect(self.view.reload)
        self.addAction(reload_action)

        self.view.load(QUrl(page_url))

        self.frame_timer = QTimer(self)
        self.frame_timer.setInterval(max(1, int(1000 / fps)))
        self.frame_timer.timeout.connect(self.capture_frame)
        self.frame_timer.start()
        self.perf = {
            "grab_ms": 0.0,
            "push_ms": 0.0,
            "frames": 0,
            "last_log": time.perf_counter(),
        }

    def _connect_permissions(self) -> None:
        page = self.view.page()
        if hasattr(page, "permissionRequested"):
            page.permissionRequested.connect(self.on_permission_requested)
        if hasattr(page, "featurePermissionRequested"):
            page.featurePermissionRequested.connect(self.on_feature_permission_requested)

    @Slot(object)
    def on_permission_requested(self, permission) -> None:
        try:
            permission.grant()
        except Exception:
            pass

    @Slot(QUrl, object)
    def on_feature_permission_requested(self, security_origin: QUrl, feature) -> None:
        self.view.page().setFeaturePermission(
            security_origin,
            feature,
            QWebEnginePage.PermissionPolicy.PermissionGrantedByUser,
        )

    @Slot(list, str)
    def on_cameras_changed(self, cameras: list, selected_device_id: str) -> None:
        self.camera_combo.blockSignals(True)
        self.camera_combo.clear()
        self.camera_combo.addItem("Default camera", "")
        selected_index = 0
        for index, camera in enumerate(cameras, start=1):
            label = camera.get("label") or f"Camera {index}"
            device_id = camera.get("deviceId", "")
            self.camera_combo.addItem(label, device_id)
            if device_id == selected_device_id:
                selected_index = index
        self.camera_combo.setCurrentIndex(selected_index)
        self.camera_combo.blockSignals(False)

    @Slot(str, str)
    def on_active_camera_changed(self, device_id: str, label: str) -> None:
        for index in range(self.camera_combo.count()):
            if self.camera_combo.itemData(index) == device_id:
                self.camera_combo.blockSignals(True)
                self.camera_combo.setCurrentIndex(index)
                self.camera_combo.blockSignals(False)
                break
        self.camera_label.setText(f"Camera: {label}")

    @Slot()
    def refresh_cameras(self) -> None:
        self.view.page().runJavaScript(
            "window.__modnetRefreshCameras && window.__modnetRefreshCameras();"
        )

    @Slot(int)
    def on_camera_selected(self, index: int) -> None:
        device_id = self.camera_combo.itemData(index) or ""
        self.view.page().runJavaScript(
            f"window.__modnetSetCamera && window.__modnetSetCamera({json.dumps(device_id)});"
        )

    @Slot()
    def capture_frame(self) -> None:
        grab_start = time.perf_counter()
        pixmap = self.view.grab()
        grab_ms = (time.perf_counter() - grab_start) * 1000.0
        if pixmap.isNull():
            return
        push_start = time.perf_counter()
        self.publisher.push_image(pixmap.toImage())
        push_ms = (time.perf_counter() - push_start) * 1000.0

        self.perf["grab_ms"] += grab_ms
        self.perf["push_ms"] += push_ms
        self.perf["frames"] += 1

        now = time.perf_counter()
        if now - self.perf["last_log"] >= 2.0 and self.perf["frames"] > 0:
            frames = self.perf["frames"]
            avg_grab = self.perf["grab_ms"] / frames
            avg_push = self.perf["push_ms"] / frames
            print(
                f"[native-perf] frames={frames} "
                f"grab={avg_grab:.1f}ms "
                f"push={avg_push:.1f}ms",
                flush=True,
            )
            self.perf["grab_ms"] = 0.0
            self.perf["push_ms"] = 0.0
            self.perf["frames"] = 0
            self.perf["last_log"] = now

    @Slot(str)
    def on_perf_reported(self, message: str) -> None:
        print(message, flush=True)

    def closeEvent(self, event) -> None:
        self.frame_timer.stop()
        self.publisher.stop()
        super().closeEvent(event)


def main() -> int:
    width = env_int("WIDTH", 1280)
    height = env_int("HEIGHT", 720)
    fps = env_int("FPS", 30)
    video_nr = env_int("VIDEO_NR", 10)
    card_label = os.environ.get("CARD_LABEL", "MODNet Virtual Camera")
    preferred_ep = os.environ.get("MODEL_EP", "auto").strip().lower()
    if preferred_ep not in {"auto", "webgpu", "wasm"}:
        preferred_ep = "auto"

    model_path = find_model(ROOT_DIR)
    video_device = str(ensure_loopback_device(video_nr, card_label))

    server = LocalServer(ROOT_DIR)
    server.start()
    page_url = (
        f"http://127.0.0.1:{server.port}/?autostart=1&capture=1&controls=0&status=0"
        f"&mirror=0&model={quote(model_path.name)}&ep={quote(preferred_ep)}"
    )

    app = QApplication(sys.argv)
    window = MainWindow(page_url, width, height, fps, video_device)
    window.show()
    try:
        return app.exec()
    finally:
        server.stop()


if __name__ == "__main__":
    raise SystemExit(main())
