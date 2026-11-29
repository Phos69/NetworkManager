"""FIFO status for reads and writes that access an apparatus."""

from contextlib import contextmanager
from threading import Condition
from uuid import uuid4


class Operations:
    def __init__(self):
        self.condition = Condition()
        self.jobs = {}

    def enqueue(self, kind, label, target):
        key = uuid4().hex
        with self.condition:
            self.jobs[key] = dict(id=key, kind=kind, label=label, target=target, phase="queued")
        return key

    def snapshot(self):
        with self.condition:
            return [job.copy() for job in self.jobs.values()]

    @contextmanager
    def run(self, key):
        def progress(step, done=0, total=0):
            with self.condition:
                self.jobs[key].update(step=step, done=done, total=total)

        try:
            with self.condition:
                self.condition.wait_for(lambda: next(iter(self.jobs), None) == key)
                self.jobs[key].update(phase="running", step="Connessione")
            yield progress
        finally:
            with self.condition:
                self.jobs.pop(key, None)
                self.condition.notify_all()
