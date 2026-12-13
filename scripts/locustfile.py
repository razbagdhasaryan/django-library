"""Opt-in read-only load scenario. Run only against infrastructure you control."""
from locust import HttpUser, between, task


class LibraryReader(HttpUser):
    wait_time = between(0.5, 1.5)

    @task(5)
    def local_catalogue(self):
        self.client.get('/explore/?source=local', name='local catalogue', timeout=10)

    @task(3)
    def search(self):
        self.client.get('/explore/?source=local&q=Fahrenheit', name='catalogue search', timeout=10)

    @task(3)
    def api_catalogue(self):
        self.client.get('/api/v1/books/?q=Fahrenheit', name='API search', timeout=10)

    @task(2)
    def home(self):
        self.client.get('/', name='homepage', timeout=10)

    @task(1)
    def ready(self):
        self.client.get('/health/ready/', name='readiness', timeout=5)
