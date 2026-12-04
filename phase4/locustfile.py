from locust import HttpUser, constant_throughput, task


class WorkUser(HttpUser):
    wait_time = constant_throughput(1)

    @task
    def work(self):
        self.client.get("/api/work?ms=150", name="/api/work")
