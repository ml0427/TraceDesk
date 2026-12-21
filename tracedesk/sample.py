"""A disposable fixture for unit tests and the isolated --self-test only."""

import tempfile
from pathlib import Path

from .files import capture

SAMPLE = {
    "AGENTS.md": """# 開發規範
- 使用 Python 標準函式庫。
- 所有商品數量一律透過 valid_quantity 檢查，不得重複實作。
- 不要更動既有公開函式的名稱。
""",
    "cart.py": '''"""金額使用整數，單位為元。"""

def valid_quantity(quantity):
    return max(0, quantity)


def subtotal(price, quantity):
    return price * valid_quantity(quantity)


def shipping(amount):
    return 0 if amount >= 500 else 60
''',
    "test_cart.py": """import unittest
from cart import subtotal, shipping


class CartTests(unittest.TestCase):
    def test_negative(self):
        self.assertEqual(subtotal(35, -2), 0)

    def test_shipping(self):
        self.assertEqual(shipping(500), 0)
        self.assertEqual(shipping(499), 60)
""",
}
DEMO_REQUEST = "把未滿 500 元的運費從 60 元調整為 70 元，其他規則不變，並同步測試。"


def create_demo(store):
    home = store.folder / "examples"
    home.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="Cart-", dir=home))
    for name, source in SAMPLE.items():
        (root / name).write_bytes(source.encode())
    snap = capture(root)
    pid = store.add(root, "購物車範例", "初始版本", "", snap, {"auto_memory": False})
    (root / "cart.py").write_bytes(
        SAMPLE["cart.py"]
        .replace("price * valid_quantity(quantity)", "price * quantity")
        .replace(">= 500 else 60", "> 500 else 70")
        .encode()
    )
    (root / "test_cart.py").write_bytes(
        SAMPLE["test_cart.py"].replace("499), 60", "499), 70").encode()
    )
    return pid
