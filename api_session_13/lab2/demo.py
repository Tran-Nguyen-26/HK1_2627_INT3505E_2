# Cần server Lab 1 chạy ở http://localhost:5000
from uetshop_sdk import APIError, UetShopClient

c = UetShopClient(api_key="sk_test_demo")

print("pricing:", c.pricing())
print("usage c2:", c.usage("c2", tier="free"))
print("usage c3:", c.usage("c3", tier="pro"))

try:
    c.usage("c1", tier="abc")
except APIError as e:
    print("APIError:", e.status, e.code)

try:
    UetShopClient(api_key="abc")
except ValueError as e:
    print("ValueError:", e)
