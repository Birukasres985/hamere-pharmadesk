import os, tempfile
os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
from datetime import date, timedelta
from fastapi.testclient import TestClient
from main import app
c = TestClient(app)
H = lambda t: {"authorization": "Bearer " + t}
def mk(user, role, owner):
    c.post("/users", json={"username": user, "password": "secret1", "role": role}, headers=H(owner))
    return c.post("/auth/login", json={"username": user, "password": "secret1"}).json()["token"]
def test_flow():
    assert c.post("/auth/setup", json={"username": "boss", "password": "secret1"}).status_code == 200
    owner = c.post("/auth/login", json={"username": "boss", "password": "secret1"}).json()["token"]
    ph, ca, sk = mk("ph", "pharmacist", owner), mk("ca", "cashier", owner), mk("sk", "storekeeper", owner)
    p1 = c.post("/products", json={"name": "Paracetamol", "price": 15}, headers=H(sk)).json()["id"]
    p2 = c.post("/products", json={"name": "Diazepam", "price": 45, "controlled": True}, headers=H(sk)).json()["id"]
    d = lambda n: str(date.today() + timedelta(days=n))
    for no, ex, q in [("OLD", 10, 5), ("NEW", 200, 50), ("DEAD", -2, 9)]:
        assert c.post("/stock/receive", json={"product_id": p1, "batch_no": no, "expiry": d(ex), "qty": q, "cost": 9, "supplier": "Wholesaler"}, headers=H(sk)).status_code == 200
    c.post("/stock/receive", json={"product_id": p2, "batch_no": "D1", "expiry": d(100), "qty": 10, "cost": 30}, headers=H(sk))
    # expired batch is never sold; first-to-expire goes first
    r = c.post("/sales", json={"lines": [{"product_id": p1, "qty": 7}]}, headers=H(ph)); assert r.status_code == 200
    assert c.get("/products", params={"q": "Paracetamol"}, headers=H(ph)).json()[0]["in_stock"] == 48
    assert c.post("/sales", json={"lines": [{"product_id": p1, "qty": 99}]}, headers=H(ph)).status_code == 409
    # controlled needs a prescription and fills the register
    assert c.post("/sales", json={"lines": [{"product_id": p2, "qty": 1}]}, headers=H(ph)).status_code == 422
    assert c.post("/sales", json={"lines": [{"product_id": p2, "qty": 1}], "prescription": "RX-1"}, headers=H(ph)).status_code == 200
    assert len(c.get("/register", headers=H(ph)).json()) == 1
    # roles
    assert c.post("/sales", json={"lines": [{"product_id": p1, "qty": 1}]}, headers=H(ca)).status_code == 403
    # queue, shift, blind close
    q = c.get("/queue", headers=H(ca)).json(); assert [x["queue_no"] for x in q] == ["Q-001", "Q-002"]
    assert c.post(f"/sales/{q[0]['id']}/pay", json={"method": "cash"}, headers=H(ca)).status_code == 409   # no shift yet
    c.post("/shifts/open", json={"float_amt": 100}, headers=H(ca))
    assert c.post(f"/sales/{q[0]['id']}/pay", json={"method": "cash"}, headers=H(ca)).status_code == 200
    assert c.post("/shifts/close", json={"counted": 205}, headers=H(ca)).status_code == 409   # queue not empty
    assert c.post(f"/sales/{q[1]['id']}/remove", headers=H(ca)).status_code == 200
    res = c.post("/shifts/close", json={"counted": 200}, headers=H(ca)).json()
    assert res["expected"] == 205 and res["gap"] == -5
    assert c.get("/suppliers", headers=H(owner)).json()[0]["owed"] == 64 * 9
    assert c.get("/reports/summary", headers=H(owner)).json()["sales"] == 105
    assert c.get("/reports/sales.csv", headers=H(owner)).text.startswith("receipt")
    assert c.get("/products").status_code == 401
