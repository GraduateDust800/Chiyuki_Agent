#!/usr/bin/env python3
import json

# Read build script
with open("build_drunken_femme.py", "r", encoding="utf-8") as f:
    code = f.read()

# The build script stops at ch1_05. Let's extend it with all remaining chapters.
# For now, just parse what we have.
exec_globals = {}
exec(code, exec_globals)
story = exec_globals["story"]
nodes = exec_globals["nodes"]

print(f"So far: {len(nodes)} nodes")
print("Need to extend with chapters 1-4 and endings...")
