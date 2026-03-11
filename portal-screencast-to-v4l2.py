#!/usr/bin/env python3
import os
import signal
import subprocess
import sys
import uuid

from gi.repository import Gio, GLib


PORTAL_BUS = "org.freedesktop.portal.Desktop"
DESKTOP_PATH = "/org/freedesktop/portal/desktop"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"

SOURCE_MONITOR = 1
SOURCE_WINDOW = 2


def token(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


class PortalError(RuntimeError):
    pass


class ScreenCastSession:
    def __init__(self) -> None:
      self.conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
      self.loop = None
      self.response = None
      self.session_handle = None

    def _wait_for_response(self, handle_path: str):
      self.response = None
      self.loop = GLib.MainLoop()

      def on_response(_conn, _sender, _path, _iface, _signal, params, _data):
        self.response = params.unpack()
        if self.loop is not None and self.loop.is_running():
          self.loop.quit()

      sub_id = self.conn.signal_subscribe(
          PORTAL_BUS,
          REQUEST_IFACE,
          "Response",
          handle_path,
          None,
          Gio.DBusSignalFlags.NONE,
          on_response,
          None,
      )
      self.loop.run()
      self.conn.signal_unsubscribe(sub_id)

      if self.response is None:
        raise PortalError("Portal request completed without a response")
      response_code, results = self.response
      if response_code != 0:
        raise PortalError(f"Portal request failed with response code {response_code}")
      return results

    def _call_request(self, method: str, signature: str, args):
      result = self.conn.call_sync(
          PORTAL_BUS,
          DESKTOP_PATH,
          SCREENCAST_IFACE,
          method,
          GLib.Variant(signature, args),
          GLib.VariantType.new("(o)"),
          Gio.DBusCallFlags.NONE,
          -1,
          None,
      )
      handle_path = result.unpack()[0]
      return self._wait_for_response(handle_path)

    def create_session(self) -> str:
      handle_token = token("handle")
      session_token = token("session")
      results = self._call_request(
          "CreateSession",
          "(a{sv})",
          ({
              "handle_token": GLib.Variant("s", handle_token),
              "session_handle_token": GLib.Variant("s", session_token),
          },),
      )
      self.session_handle = results["session_handle"]
      return self.session_handle

    def select_sources(self) -> None:
      if self.session_handle is None:
        raise PortalError("ScreenCast session has not been created")
      self._call_request(
          "SelectSources",
          "(oa{sv})",
          (
              self.session_handle,
              {
                  "handle_token": GLib.Variant("s", token("select")),
                  "types": GLib.Variant("u", SOURCE_WINDOW | SOURCE_MONITOR),
                  "multiple": GLib.Variant("b", False),
              },
          ),
      )

    def start(self):
      if self.session_handle is None:
        raise PortalError("ScreenCast session has not been created")
      results = self._call_request(
          "Start",
          "(osa{sv})",
          (
              self.session_handle,
              "",
              {
                  "handle_token": GLib.Variant("s", token("start")),
              },
          ),
      )
      streams = results.get("streams", [])
      if not streams:
        raise PortalError("Portal returned no PipeWire streams")
      node_id = streams[0][0]
      return node_id

    def open_pipewire_remote(self) -> int:
      if self.session_handle is None:
        raise PortalError("ScreenCast session has not been created")
      result, fd_list = self.conn.call_with_unix_fd_list_sync(
          PORTAL_BUS,
          DESKTOP_PATH,
          SCREENCAST_IFACE,
          "OpenPipeWireRemote",
          GLib.Variant("(oa{sv})", (self.session_handle, {})),
          GLib.VariantType.new("(h)"),
          Gio.DBusCallFlags.NONE,
          -1,
          None,
          None,
      )
      fd_index = result.unpack()[0]
      return fd_list.get(fd_index)

    def close(self) -> None:
      if self.session_handle is None:
        return
      try:
        self.conn.call_sync(
            PORTAL_BUS,
            self.session_handle,
            SESSION_IFACE,
            "Close",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
        )
      except GLib.Error:
        pass


def require_cmd(name: str) -> None:
    if subprocess.call(["bash", "-lc", f"command -v {name} >/dev/null 2>&1"]) != 0:
        raise SystemExit(f"Missing required command: {name}")


def main() -> int:
    if len(sys.argv) != 5:
        print(
            "Usage: portal-screencast-to-v4l2.py <device> <width> <height> <fps>",
            file=sys.stderr,
        )
        return 1

    device, width, height, fps = sys.argv[1:]
    require_cmd("gst-launch-1.0")

    portal = ScreenCastSession()
    child = None
    remote_fd = None

    def terminate(*_args):
        if child is not None and child.poll() is None:
            child.terminate()

    signal.signal(signal.SIGINT, terminate)
    signal.signal(signal.SIGTERM, terminate)

    try:
        print("Requesting PipeWire screencast permission.")
        print("Select the Chromium MODNet window in the portal dialog.")
        portal.create_session()
        portal.select_sources()
        node_id = portal.start()
        remote_fd = portal.open_pipewire_remote()

        cmd = [
            "gst-launch-1.0",
            "-e",
            f"pipewiresrc",
            f"fd={remote_fd}",
            f"target-object={node_id}",
            "do-timestamp=true",
            "keepalive-time=1000",
            "!",
            "queue",
            "max-size-buffers=2",
            "leaky=downstream",
            "!",
            "videoconvert",
            "!",
            "videoscale",
            "!",
            "videorate",
            "!",
            f"video/x-raw,format=YUY2,width={width},height={height},framerate={fps}/1",
            "!",
            "v4l2sink",
            f"device={device}",
            "sync=false",
        ]

        print(f"Streaming selected PipeWire source to {device}.")
        child = subprocess.Popen(cmd, pass_fds=[remote_fd])
        return child.wait()
    except PortalError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if remote_fd is not None:
            try:
                os.close(remote_fd)
            except OSError:
                pass
        portal.close()


if __name__ == "__main__":
    raise SystemExit(main())
