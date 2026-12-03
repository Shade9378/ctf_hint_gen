import threading


class Visits:
    def __init__(self):
        self.events = set()
        self.lock = threading.Lock()

    def record(self, event_id):
        with self.lock:
            self.events.add(event_id)
            return len(self.events)

    def count(self):
        with self.lock:
            return len(self.events)
