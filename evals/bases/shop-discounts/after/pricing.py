"""Order pricing for the shop."""


def order_discount(prices):
    total = sum(prices)
    if total >= 100:
        discount = total * 0.10
        return min(discount, 50)
    return 0


def order_total(prices):
    return sum(prices) - order_discount(prices)
