"""Entry point for the leak news workflow."""

import argparse

from app import run


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--prepare", action="store_true")
    group.add_argument("--deliver", action="store_true")
    args = parser.parse_args()
    phase = "prepare" if args.prepare else "deliver" if args.deliver else "both"
    run("leak", phase=phase)
