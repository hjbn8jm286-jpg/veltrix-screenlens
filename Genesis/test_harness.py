"""Trusted fixed unittest harness, launched by absolute path under Python -I -S.

Import the real standard library before exposing the candidate import directory.
Counts come from TestResult, never candidate stdout. This is not a hostile-code
sandbox: candidate code still executes under the same OS account.
"""
import json
import os
from pathlib import Path
import sys
import unittest


def main():
    target=Path(sys.argv[1]).resolve()
    output=Path(sys.argv[2]).resolve()
    loader=unittest.TestLoader()
    runner=unittest.TextTestRunner(stream=sys.stderr,verbosity=2)
    # unittest/json and their standard dependencies are already imported.
    suite=loader.discover(str(target),pattern="test*.py",top_level_dir=str(target))
    result=runner.run(suite)
    record={"format":"vlens.unittest-result/1","tests":result.testsRun,
            "failures":len(result.failures),"errors":len(result.errors),
            "skipped":len(result.skipped),"unexpected_successes":len(result.unexpectedSuccesses),
            "successful":result.wasSuccessful(),"framework":str(unittest.__file__)}
    with output.open("x",encoding="utf-8") as file:
        json.dump(record,file,sort_keys=True)
        file.flush();os.fsync(file.fileno())
    raise SystemExit(0 if record["successful"] else 1)


if __name__=="__main__":main()
