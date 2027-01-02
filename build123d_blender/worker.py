""" Copyright 2026 Tim Hutton

    This file is part of build123d_blender.

    build123d_blender is free software: you can redistribute it and/or modify
    it under the terms of the GNU General Public License as published by
    the Free Software Foundation, either version 3 of the License, or
    (at your option) any later version.

    build123d_blender is distributed in the hope that it will be useful,
    but WITHOUT ANY WARRANTY; without even the implied warranty of
    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
    GNU General Public License for more details.

    You should have received a copy of the GNU General Public License
    along with build123d_blender. If not, see <http://www.gnu.org/licenses/>."""

"""The Blender side of the background processes that run build123d scripts."""

import os
import queue
import subprocess
import sys
import threading

from . import runner


def find_python():
    """Find Blender's own Python program."""
    name = "python.exe" if sys.platform == "win32" else f"python{sys.version_info.major}.{sys.version_info.minor}"
    for path in (sys.executable, os.path.join(sys.prefix, "bin", name), os.path.join(sys.prefix, name)):
        if path and os.path.basename(path).lower().startswith("python") and os.path.isfile(path):
            return path
    raise FileNotFoundError("Blender's Python program was not found")


class Worker:
    """A background process that runs one script at a time. Raises OSError if it can't be started."""

    def __init__(self):
        flags = 0
        if sys.platform == "win32":
            # no console window, and let Blender have the processor first
            flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
        self.ready = False  # has it finished loading build123d?
        self.last_used = 0  # when it last finished something
        self.messages = queue.Queue()
        self.process = subprocess.Popen(
            [find_python(), "-I", "-u", "-X", "utf8", runner.__file__],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
        # (these threads never touch bpy, which isn't thread-safe)
        self.output_thread = threading.Thread(target=self._read_output, daemon=True)
        self.output_thread.start()
        threading.Thread(target=self._read_messages, daemon=True).start()
        self.send([path for path in sys.path if path])

    def _read_output(self):
        for line in self.process.stderr:
            self.messages.put(("output", line.decode("utf8", "replace")))

    def _read_messages(self):
        try:
            while (message := runner.read_message(self.process.stdout)) is not None:
                self.messages.put(message)
        except Exception as error:
            self.messages.put(("output", f"build123d_blender: {error}\n"))
        self.output_thread.join(timeout=1)
        self.messages.put(("exit", self.process.wait()))

    def send(self, message):
        try:
            runner.write_message(self.process.stdin, message)
        except OSError:
            pass  # it has stopped: poll() will say so

    def poll(self):
        """Return the messages that have arrived, as (kind, value), without waiting."""
        messages = []
        while not self.messages.empty():
            messages.append(self.messages.get())
        return messages

    def kill(self):
        self.process.kill()
