"""Estimate OpenCode Console token costs from the published 2026-11-12 rate card.
No network calls, no tokens consumed. Rates may change.
"""
import argparse
from decimal import Decimal

RATES = {
    "DeepSeek V4.1 Flash Free (limited-time)": ("0", "0"),
    "GPT-6 Luna": ("0.10", "0.50"),
    "DeepSeek V4.1 Flash (paid, Console)": ("0.30", "1.20"),
}


def dollars(input_tokens: int, output_tokens: int, prices: tuple[str, str]) -> Decimal:
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("Token counts must be non-negative")
    a, b = map(Decimal, prices)
    return (Decimal(input_tokens) * a + Decimal(output_tokens) * b) / Decimal(1_000_000)


def main():
    parser = argparse.ArgumentParser(description="Estimate model spend; no actual API calls")
    parser.add_argument("--input", type=int, default=30000, help="Total uncached input tokens")
    parser.add_argument("--output", type=int, default=6000, help="Total output tokens")
    parser.add_argument("--articles", type=int, default=30, help="Article count for monthly estimate")
    args = parser.parse_args()
    if min(args.input, args.output, args.articles) < 0:
        parser.error("All counts must be non-negative")
    if args.input + args.output > 272_000:
        parser.error("GPT-6 Luna's >272K token tier is not estimated by this simplified script")
    print(f"Estimated OpenCode Console costs | {args.input:,} input, {args.output:,} output tokens")
    print("Model                                   Per article       For articles")
    for name, rates in RATES.items():
        per = dollars(args.input, args.output, rates)
        print(f"{name:<41} ${per:.5f}           ${per * args.articles:.4f}")
    print("Rates: 2026-11-12; uncached input, no extra tools; paid model access requires separate billing.")


if __name__ == "__main__":
    main()
