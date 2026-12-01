"""PharmaDesk API: FastAPI + SQLAlchemy. SQLite by default, PostgreSQL via DATABASE_URL."""
import csv, hashlib, hmac, io, os, secrets
from datetime import date, datetime, timedelta, timezone
import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, DateTime, create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

DB_URL = os.getenv("DATABASE_URL", "sqlite:///./pharmadesk.db")
for _old in ("postgres://", "postgresql://"):   # name the driver so SQLAlchemy uses psycopg2
    if DB_URL.startswith(_old):
        DB_URL = "postgresql+psycopg2://" + DB_URL[len(_old):]
        break
SECRET = os.getenv("SECRET_KEY") or secrets.token_hex(32)   # set SECRET_KEY in production
engine = create_engine(DB_URL, connect_args={"check_same_thread": False} if DB_URL.startswith("sqlite") else {})
SessionLocal = sessionmaker(engine, expire_on_commit=False)
now = lambda: datetime.now(timezone.utc)

class Base(DeclarativeBase): pass
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    pw: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))  # owner, pharmacist, cashier, storekeeper
class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    barcode: Mapped[str] = mapped_column(String(50), default="", index=True)
    price: Mapped[float] = mapped_column(Float)
    controlled: Mapped[bool] = mapped_column(Boolean, default=False)
class Supplier(Base):
    __tablename__ = "suppliers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
class Batch(Base):
    __tablename__ = "batches"
    id: Mapped[int] = mapped_column(primary_key=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"))
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"), nullable=True)
    batch_no: Mapped[str] = mapped_column(String(50))
    expiry: Mapped[date]
    qty: Mapped[int] = mapped_column(Integer)          # remaining
    qty_in: Mapped[int] = mapped_column(Integer)       # received (what you owe the supplier for)
    cost: Mapped[float] = mapped_column(Float, default=0)
    product: Mapped[Product] = relationship()
class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
class Sale(Base):
    __tablename__ = "sales"
    id: Mapped[int] = mapped_column(primary_key=True)
    queue_no: Mapped[str] = mapped_column(String(20))
    receipt_no: Mapped[str | None] = mapped_column(String(20), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued, paid, removed
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    prepared_by: Mapped[str] = mapped_column(String(50))
    cashier: Mapped[str | None] = mapped_column(String(50), nullable=True)
    method: Mapped[str | None] = mapped_column(String(20), nullable=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), nullable=True)
    total: Mapped[float] = mapped_column(Float, default=0)
    items: Mapped[list["SaleItem"]] = relationship(cascade="all, delete-orphan")
class SaleItem(Base):
    __tablename__ = "sale_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    sale_id: Mapped[int] = mapped_column(ForeignKey("sales.id"))
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"))
    name: Mapped[str] = mapped_column(String(120))
    qty: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Float)
    cost: Mapped[float] = mapped_column(Float)
class Payment(Base):   # customer payments (kind=customer) and supplier payments (kind=supplier)
    __tablename__ = "payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    party_id: Mapped[int] = mapped_column(Integer)
    amount: Mapped[float] = mapped_column(Float)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
class Shift(Base):
    __tablename__ = "shifts"
    id: Mapped[int] = mapped_column(primary_key=True)
    cashier: Mapped[str] = mapped_column(String(50))
    opened: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    float_amt: Mapped[float] = mapped_column(Float, default=0)
    closed: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expected: Mapped[float | None] = mapped_column(Float, nullable=True)
    counted: Mapped[float | None] = mapped_column(Float, nullable=True)
class RegisterEntry(Base):   # narcotic / psychotropic register
    __tablename__ = "register"
    id: Mapped[int] = mapped_column(primary_key=True)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    product: Mapped[str] = mapped_column(String(120))
    batch_no: Mapped[str] = mapped_column(String(50))
    qty: Mapped[int] = mapped_column(Integer)
    prescription: Mapped[str] = mapped_column(String(80))
    dispensed_by: Mapped[str] = mapped_column(String(50))
class WriteOff(Base):
    __tablename__ = "writeoffs"
    id: Mapped[int] = mapped_column(primary_key=True)
    created: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    product: Mapped[str] = mapped_column(String(120))
    batch_no: Mapped[str] = mapped_column(String(50))
    qty: Mapped[int] = mapped_column(Integer)
    value: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(60))
    by: Mapped[str] = mapped_column(String(50))
Base.metadata.create_all(engine)

# ---------- auth ----------
def hash_pw(p, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt + "$" + hashlib.pbkdf2_hmac("sha256", p.encode(), salt.encode(), 200_000).hex()
def check_pw(p, h):
    salt, _ = h.split("$"); return hmac.compare_digest(hash_pw(p, salt), h)
def db():
    s = SessionLocal()
    try: yield s
    finally: s.close()
from fastapi import Header
def need(*roles):
    def dep(authorization: str = Header(default=""), s: Session = Depends(db)) -> User:
        try: uid = jwt.decode(authorization.removeprefix("Bearer "), SECRET, algorithms=["HS256"])["sub"]
        except Exception: raise HTTPException(401, "Log in first.")
        u = s.get(User, int(uid))
        if not u: raise HTTPException(401, "Unknown user.")
        if roles and u.role not in roles and u.role != "owner":
            raise HTTPException(403, f"Your role ({u.role}) cannot do this.")
        return u
    return dep

app = FastAPI(title="PharmaDesk API")
class Login(BaseModel): username: str; password: str = Field(min_length=6)
class NewUser(Login): role: str = Field(pattern="^(owner|pharmacist|cashier|storekeeper)$")

@app.post("/auth/setup")
def setup(b: Login, s: Session = Depends(db)):
    if s.scalar(select(func.count(User.id))): raise HTTPException(409, "Already set up.")
    s.add(User(username=b.username, pw=hash_pw(b.password), role="owner")); s.commit(); return {"ok": True}
@app.get("/auth/status")
def auth_status(s: Session = Depends(db)):
    return {"setup_done": bool(s.scalar(select(func.count(User.id))))}
@app.post("/auth/login")
def login(b: Login, s: Session = Depends(db)):
    u = s.scalar(select(User).where(User.username == b.username))
    if not u or not check_pw(b.password, u.pw): raise HTTPException(401, "Wrong username or password.")
    tok = jwt.encode({"sub": str(u.id), "exp": now() + timedelta(hours=12)}, SECRET, algorithm="HS256")
    return {"token": tok, "role": u.role}
@app.post("/users")
def add_user(b: NewUser, s: Session = Depends(db), me: User = Depends(need("owner"))):
    if s.scalar(select(User).where(User.username == b.username)): raise HTTPException(409, "Username taken.")
    s.add(User(username=b.username, pw=hash_pw(b.password), role=b.role)); s.commit(); return {"ok": True}

# ---------- products & stock ----------
class ProductIn(BaseModel): name: str; barcode: str = ""; price: float = Field(gt=0); controlled: bool = False
@app.post("/products")
def add_product(b: ProductIn, s: Session = Depends(db), me: User = Depends(need("storekeeper", "pharmacist"))):
    p = Product(**b.model_dump()); s.add(p)
    try: s.commit()
    except Exception: raise HTTPException(409, "Product already exists.")
    return {"id": p.id}
@app.get("/products")
def products(q: str = "", s: Session = Depends(db), me: User = Depends(need())):
    st = select(Product).where(Product.name.ilike(f"%{q}%") | (Product.barcode == q)).limit(50)
    return [{"id": p.id, "name": p.name, "barcode": p.barcode, "price": p.price, "controlled": p.controlled, "in_stock": stock_of(s, p.id)} for p in s.scalars(st)]
def stock_of(s, pid):
    return s.scalar(select(func.coalesce(func.sum(Batch.qty), 0)).where(Batch.product_id == pid, Batch.qty > 0, Batch.expiry >= date.today()))
class Receive(BaseModel):
    product_id: int; batch_no: str; expiry: date; qty: int = Field(gt=0); cost: float = Field(ge=0, default=0); supplier: str = ""
@app.post("/stock/receive")
def receive(b: Receive, s: Session = Depends(db), me: User = Depends(need("storekeeper", "pharmacist"))):
    if not s.get(Product, b.product_id): raise HTTPException(404, "Unknown product.")
    sid = None
    if b.supplier:
        sup = s.scalar(select(Supplier).where(Supplier.name == b.supplier)) or Supplier(name=b.supplier)
        s.add(sup); s.flush(); sid = sup.id
    bt = Batch(product_id=b.product_id, supplier_id=sid, batch_no=b.batch_no, expiry=b.expiry, qty=b.qty, qty_in=b.qty, cost=b.cost)
    s.add(bt); s.commit(); return {"batch_id": bt.id}
@app.get("/expiry")
def expiry(days: int = 90, s: Session = Depends(db), me: User = Depends(need())):
    lim = date.today() + timedelta(days=days)
    rows = s.scalars(select(Batch).where(Batch.qty > 0, Batch.expiry <= lim).order_by(Batch.expiry)).all()
    return [{"batch_id": b.id, "product": b.product.name, "batch_no": b.batch_no, "expiry": b.expiry, "qty": b.qty,
             "days_left": (b.expiry - date.today()).days, "value_at_cost": b.qty * b.cost} for b in rows]
@app.post("/stock/{batch_id}/write-off")
def write_off(batch_id: int, reason: str = "expired", s: Session = Depends(db), me: User = Depends(need("pharmacist", "storekeeper"))):
    b = s.get(Batch, batch_id)
    if not b or b.qty <= 0: raise HTTPException(404, "Nothing to write off.")
    s.add(WriteOff(product=b.product.name, batch_no=b.batch_no, qty=b.qty, value=b.qty * b.cost, reason=reason, by=me.username)); b.qty = 0; s.commit(); return {"ok": True}

# ---------- sales queue ----------
class Line(BaseModel): product_id: int; qty: int = Field(gt=0)
class SaleIn(BaseModel): lines: list[Line] = Field(min_length=1); prescription: str = ""; customer_id: int | None = None
@app.post("/sales")
def create_sale(b: SaleIn, s: Session = Depends(db), me: User = Depends(need("pharmacist"))):
    """Pharmacist prepares a sale: first-to-expire batches are reserved and the sale joins the queue."""
    n = (s.scalar(select(func.count(Sale.id))) or 0) + 1
    sale = Sale(queue_no=f"Q-{n:03d}", prepared_by=me.username, customer_id=b.customer_id); s.add(sale)
    for ln in b.lines:
        p = s.get(Product, ln.product_id)
        if not p: raise HTTPException(404, f"Unknown product {ln.product_id}.")
        if p.controlled and not b.prescription: raise HTTPException(422, f"{p.name} is controlled: a prescription number is required.")
        need_q = ln.qty
        for bt in s.scalars(select(Batch).where(Batch.product_id == p.id, Batch.qty > 0, Batch.expiry >= date.today()).order_by(Batch.expiry).with_for_update()):
            if not need_q: break
            t = min(need_q, bt.qty); bt.qty -= t; need_q -= t
            sale.items.append(SaleItem(batch_id=bt.id, name=p.name, qty=t, price=p.price, cost=bt.cost))
            if p.controlled: s.add(RegisterEntry(product=p.name, batch_no=bt.batch_no, qty=t, prescription=b.prescription, dispensed_by=me.username))
        if need_q: s.rollback(); raise HTTPException(409, f"Not enough unexpired stock for {p.name}.")
    sale.total = sum(i.qty * i.price for i in sale.items); s.commit()
    return {"id": sale.id, "queue_no": sale.queue_no, "total": sale.total}
@app.get("/queue")
def queue(s: Session = Depends(db), me: User = Depends(need("cashier", "pharmacist"))):
    return [{"id": x.id, "queue_no": x.queue_no, "total": x.total, "prepared_by": x.prepared_by, "items": len(x.items)}
            for x in s.scalars(select(Sale).where(Sale.status == "queued").order_by(Sale.id))]
class Pay(BaseModel): method: str = Field(pattern="^(cash|card|bank|mobile|credit)$"); customer_id: int | None = None
@app.post("/sales/{sid}/pay")
def pay(sid: int, b: Pay, s: Session = Depends(db), me: User = Depends(need("cashier"))):
    sh = s.scalar(select(Shift).where(Shift.cashier == me.username, Shift.closed.is_(None)))
    if not sh: raise HTTPException(409, "Open your shift first.")
    sale = s.get(Sale, sid)
    if not sale or sale.status != "queued": raise HTTPException(404, "Sale is not in the queue.")
    cust = b.customer_id or sale.customer_id
    if b.method == "credit" and not cust: raise HTTPException(422, "Credit needs a customer.")
    k = (s.scalar(select(func.count(Sale.id)).where(Sale.status == "paid")) or 0) + 1
    sale.status, sale.method, sale.cashier, sale.paid_at, sale.customer_id, sale.receipt_no = "paid", b.method, me.username, now(), cust, f"R-{k:05d}"
    s.commit(); return {"receipt_no": sale.receipt_no, "total": sale.total}
@app.post("/sales/{sid}/remove")
def remove(sid: int, s: Session = Depends(db), me: User = Depends(need("cashier", "pharmacist"))):
    sale = s.get(Sale, sid)
    if not sale or sale.status != "queued": raise HTTPException(404, "Sale is not in the queue.")
    for i in sale.items: s.get(Batch, i.batch_id).qty += i.qty   # put the stock back
    sale.status = "removed"; s.commit(); return {"ok": True}

# ------- till (blind count) ----------
class Open(BaseModel): float_amt: float = Field(ge=0, default=0)
@app.post("/shifts/open")
def open_shift(b: Open, s: Session = Depends(db), me: User = Depends(need("cashier"))):
    if s.scalar(select(Shift).where(Shift.cashier == me.username, Shift.closed.is_(None))): raise HTTPException(409, "Shift already open.")
    s.add(Shift(cashier=me.username, float_amt=b.float_amt)); s.commit(); return {"ok": True}
class Close(BaseModel): counted: float = Field(ge=0)
@app.post("/shifts/close")
def close_shift(b: Close, s: Session = Depends(db), me: User = Depends(need("cashier"))):
    """The cashier sends the counted cash first; the expected amount is revealed only in the response."""
    sh = s.scalar(select(Shift).where(Shift.cashier == me.username, Shift.closed.is_(None)))
    if not sh: raise HTTPException(409, "No open shift.")
    if s.scalar(select(func.count(Sale.id)).where(Sale.status == "queued")): raise HTTPException(409, "Finish or remove the sales still in the queue.")
    cash = s.scalar(select(func.coalesce(func.sum(Sale.total), 0)).where(Sale.cashier == me.username, Sale.method == "cash", Sale.paid_at >= sh.opened))
    sh.expected, sh.counted, sh.closed = sh.float_amt + cash, b.counted, now(); s.commit()
    return {"expected": sh.expected, "counted": b.counted, "gap": b.counted - sh.expected}

# ------- credit & suppliers ----------
@app.post("/customers")
def add_customer(name: str, s: Session = Depends(db), me: User = Depends(need("cashier", "pharmacist"))):
    c = Customer(name=name); s.add(c); s.commit(); return {"id": c.id}
@app.get("/customers")
def customers(s: Session = Depends(db), me: User = Depends(need())):
    out = []
    for c in s.scalars(select(Customer)):
        owed = s.scalar(select(func.coalesce(func.sum(Sale.total), 0)).where(Sale.customer_id == c.id, Sale.method == "credit", Sale.status == "paid"))
        paid = s.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.kind == "customer", Payment.party_id == c.id))
        out.append({"id": c.id, "name": c.name, "balance": owed - paid})
    return out
@app.post("/customers/{cid}/payments")
def customer_pay(cid: int, amount: float, s: Session = Depends(db), me: User = Depends(need("cashier"))):
    s.add(Payment(kind="customer", party_id=cid, amount=amount)); s.commit(); return {"ok": True}
@app.get("/suppliers")
def suppliers(s: Session = Depends(db), me: User = Depends(need("owner", "storekeeper"))):
    out = []
    for x in s.scalars(select(Supplier)):
        bought = s.scalar(select(func.coalesce(func.sum(Batch.qty_in * Batch.cost), 0)).where(Batch.supplier_id == x.id))
        paid = s.scalar(select(func.coalesce(func.sum(Payment.amount), 0)).where(Payment.kind == "supplier", Payment.party_id == x.id))
        out.append({"id": x.id, "name": x.name, "owed": bought - paid})
    return out
@app.post("/suppliers/{sid}/payments")
def supplier_pay(sid: int, amount: float, s: Session = Depends(db), me: User = Depends(need("owner"))):
    s.add(Payment(kind="supplier", party_id=sid, amount=amount)); s.commit(); return {"ok": True}

# ---------- registers & reports ----------
@app.get("/register")
def register(s: Session = Depends(db), me: User = Depends(need("pharmacist"))):
    return [{"time": r.created, "product": r.product, "batch": r.batch_no, "qty": r.qty, "prescription": r.prescription, "by": r.dispensed_by} for r in s.scalars(select(RegisterEntry).order_by(RegisterEntry.id.desc()))]
@app.get("/reports/summary")
def summary(s: Session = Depends(db), me: User = Depends(need("owner"))):
    items = s.execute(select(func.coalesce(func.sum(SaleItem.qty * SaleItem.price), 0), func.coalesce(func.sum(SaleItem.qty * SaleItem.cost), 0)).join(Sale).where(Sale.status == "paid")).one()
    lost = s.scalar(select(func.coalesce(func.sum(WriteOff.value), 0)))
    return {"sales": items[0], "margin": items[0] - items[1], "written_off": lost}
@app.get("/reports/sales.csv")
def sales_csv(s: Session = Depends(db), me: User = Depends(need("owner"))):
    buf = io.StringIO(); w = csv.writer(buf); w.writerow(["receipt", "paid_at", "method", "cashier", "prepared_by", "total"])
    for x in s.scalars(select(Sale).where(Sale.status == "paid").order_by(Sale.id)): w.writerow([x.receipt_no, x.paid_at, x.method, x.cashier, x.prepared_by, x.total])
    buf.seek(0); return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv")


app.mount("/", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static"), html=True), name="web")