import itertools, random, re
from locust import HttpUser, task, between
ids=itertools.count()
class Person(HttpUser):
    wait_time=between(1,3)
    def on_start(self):
        self.n=next(ids)%100; self.admin=self.n<5
        self.client.get("/login/",name="GET /login/")
        r=self.client.post("/login/",{"username":f"load{self.n}","password":"Load-Pass-91!","csrfmiddlewaretoken":self.client.cookies.get("csrftoken","")},name="POST /login/",allow_redirects=False)
        if r.status_code!=302: raise RuntimeError("login failed %s"%r.status_code)
    @task(3)
    def dashboard(self): self.client.get("/",name="dashboard")
    @task(5)
    def leads(self): self.client.get(("/leads/all/" if self.admin else "/leads/mine/")+f"?page={random.randint(1,5)}",name="leads list")
    @task(3)
    def search(self): self.client.get(("/leads/all/" if self.admin else "/leads/mine/")+"?q="+random.choice(["Amit","Neha","Rohit","90000"]),name="leads search")
    @task(2)
    def contacts(self): self.client.get("/contacts/?q=Contact+%d"%random.randint(1,999),name="contacts search")
    @task(2)
    def followups(self): self.client.get("/leads/follow-ups/",name="follow-ups")
    @task(1)
    def reports(self):
        if self.admin: self.client.get("/reports/",name="reports")
    @task(1)
    def health(self): self.client.get("/healthz/",name="healthz")
