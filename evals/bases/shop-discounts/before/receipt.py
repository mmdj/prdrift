"""The receipt a customer gets with an order."""

import pricing


def receipt_lines(prices):
    lines = [f"Item: {price:.2f}" for price in prices]
    lines.append(f"Total: {pricing.order_total(prices):.2f}")
    return lines
