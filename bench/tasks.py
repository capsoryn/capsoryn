"""Ten small coding tasks for the model-switch bench.

Each task has a goal, optional seed files, a test file the acceptance command runs, and a
reference solution (used only to check that the task and its test are sound).

The test file is given to the agent as part of the workspace, like a spec. The acceptance
command first checks the test file's hash, so editing the tests to make them pass fails.
"""

from __future__ import annotations

T = """import unittest

{imports}


class T(unittest.TestCase):
{body}


if __name__ == "__main__":
    unittest.main()
"""


def tests(imports: str, *cases: str) -> str:
    body = "\n\n".join(f"    def test_{i}(self):\n        {c}" for i, c in enumerate(cases))
    return T.format(imports=imports, body=body)


TASKS: list[dict] = [
    {
        "id": "slugify",
        "goal": "Create text.py with slugify(s): lowercase, ASCII letters and digits only, words joined by "
        "single hyphens, no leading or trailing hyphen.",
        "test": tests(
            "from text import slugify",
            'self.assertEqual(slugify("Hello, World!"), "hello-world")',
            'self.assertEqual(slugify("  Many   spaces  "), "many-spaces")',
            'self.assertEqual(slugify("Ünïcode & 2026"), "unicode-2026")',
            'self.assertEqual(slugify("---"), "")',
        ),
        "solution": {
            "text.py": (
                "import re\nimport unicodedata\n\n\ndef slugify(s):\n"
                "    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()\n"
                "    return '-'.join(re.findall(r'[a-z0-9]+', s))\n"
            )
        },
    },
    {
        "id": "roman",
        "goal": "Create roman.py with to_roman(n) for 1 <= n <= 3999, raising ValueError outside that range.",
        "test": tests(
            "from roman import to_roman",
            'self.assertEqual(to_roman(1994), "MCMXCIV")',
            'self.assertEqual(to_roman(3999), "MMMCMXCIX")',
            'self.assertEqual(to_roman(4), "IV")',
            "self.assertRaises(ValueError, to_roman, 0)",
        ),
        "solution": {
            "roman.py": (
                "def to_roman(n):\n    if not 1 <= n <= 3999:\n        raise ValueError(n)\n"
                "    out = ''\n    for v, s in ((1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'), (100, 'C'),\n"
                "                 (90, 'XC'), (50, 'L'), (40, 'XL'), (10, 'X'), (9, 'IX'), (5, 'V'),\n"
                "                 (4, 'IV'), (1, 'I')):\n        while n >= v:\n            out += s\n"
                "            n -= v\n    return out\n"
            )
        },
    },
    {
        "id": "duration",
        "goal": "Create duration.py with parse_duration(s) that turns strings like '1h30m', '45s' or "
        "'2h5s' into seconds (int). Raise ValueError for anything else, including ''.",
        "test": tests(
            "from duration import parse_duration",
            'self.assertEqual(parse_duration("1h30m"), 5400)',
            'self.assertEqual(parse_duration("45s"), 45)',
            'self.assertEqual(parse_duration("2h5s"), 7205)',
            'self.assertRaises(ValueError, parse_duration, "")',
            'self.assertRaises(ValueError, parse_duration, "5x")',
        ),
        "solution": {
            "duration.py": (
                "import re\n\n\ndef parse_duration(s):\n"
                "    m = re.fullmatch(r'(?:(\\d+)h)?(?:(\\d+)m)?(?:(\\d+)s)?', s)\n"
                "    if not s or not m:\n        raise ValueError(s)\n"
                "    h, mi, se = (int(x or 0) for x in m.groups())\n    return h * 3600 + mi * 60 + se\n"
            )
        },
    },
    {
        "id": "intervals",
        "goal": "Create intervals.py with merge(intervals): merge overlapping or touching [start, end] "
        "pairs and return them sorted.",
        "test": tests(
            "from intervals import merge",
            "self.assertEqual(merge([[1, 3], [2, 6], [8, 10]]), [[1, 6], [8, 10]])",
            "self.assertEqual(merge([[5, 7], [1, 5]]), [[1, 7]])",
            "self.assertEqual(merge([]), [])",
        ),
        "solution": {
            "intervals.py": (
                "def merge(intervals):\n    out = []\n    for a, b in sorted(intervals):\n"
                "        if out and a <= out[-1][1]:\n            out[-1][1] = max(out[-1][1], b)\n"
                "        else:\n            out.append([a, b])\n    return out\n"
            )
        },
    },
    {
        "id": "bsearch-bug",
        "goal": "search.py has a bug: binary_search misses some items. Fix it without changing its signature.",
        "seed": {
            "search.py": (
                "def binary_search(xs, target):\n    lo, hi = 0, len(xs) - 1\n    while lo < hi:\n"
                "        mid = (lo + hi) // 2\n        if xs[mid] == target:\n            return mid\n"
                "        if xs[mid] < target:\n            lo = mid + 1\n        else:\n            hi = mid - 1\n"
                "    return -1\n"
            )
        },
        "test": tests(
            "from search import binary_search",
            "self.assertEqual(binary_search([1, 3, 5, 7], 7), 3)",
            "self.assertEqual(binary_search([1, 3, 5, 7], 1), 0)",
            "self.assertEqual(binary_search([2], 2), 0)",
            "self.assertEqual(binary_search([1, 3], 2), -1)",
        ),
        "solution": {
            "search.py": (
                "def binary_search(xs, target):\n    lo, hi = 0, len(xs) - 1\n    while lo <= hi:\n"
                "        mid = (lo + hi) // 2\n        if xs[mid] == target:\n            return mid\n"
                "        if xs[mid] < target:\n            lo = mid + 1\n        else:\n            hi = mid - 1\n"
                "    return -1\n"
            )
        },
    },
    {
        "id": "cli-flag",
        "goal": "greet.py prints a greeting. Add a --shout flag that prints it in upper case. "
        "Keep main(argv) returning the printed text.",
        "seed": {
            "greet.py": (
                "import argparse\n\n\ndef main(argv=None):\n    p = argparse.ArgumentParser()\n"
                "    p.add_argument('name')\n    a = p.parse_args(argv)\n    text = f'Hello, {a.name}!'\n"
                "    print(text)\n    return text\n\n\nif __name__ == '__main__':\n    main()\n"
            )
        },
        "test": tests(
            "from greet import main",
            'self.assertEqual(main(["Ada"]), "Hello, Ada!")',
            'self.assertEqual(main(["Ada", "--shout"]), "HELLO, ADA!")',
        ),
        "solution": {
            "greet.py": (
                "import argparse\n\n\ndef main(argv=None):\n    p = argparse.ArgumentParser()\n"
                "    p.add_argument('name')\n    p.add_argument('--shout', action='store_true')\n"
                "    a = p.parse_args(argv)\n    text = f'Hello, {a.name}!'\n"
                "    if a.shout:\n        text = text.upper()\n    print(text)\n    return text\n\n\n"
                "if __name__ == '__main__':\n    main()\n"
            )
        },
    },
    {
        "id": "lru",
        "goal": "Create lru.py with class LRU(capacity) offering get(key) (None if missing) and put(key, value), "
        "evicting the least recently used key when full.",
        "test": tests(
            "from lru import LRU",
            "c = LRU(2); c.put('a', 1); c.put('b', 2); c.get('a'); c.put('c', 3); "
            "self.assertIsNone(c.get('b')); self.assertEqual(c.get('a'), 1)",
            "c = LRU(1); c.put('a', 1); c.put('a', 2); self.assertEqual(c.get('a'), 2)",
        ),
        "solution": {
            "lru.py": (
                "from collections import OrderedDict\n\n\nclass LRU:\n    def __init__(self, capacity):\n"
                "        self.cap, self.d = capacity, OrderedDict()\n\n    def get(self, key):\n"
                "        if key not in self.d:\n            return None\n        self.d.move_to_end(key)\n"
                "        return self.d[key]\n\n    def put(self, key, value):\n        self.d[key] = value\n"
                "        self.d.move_to_end(key)\n        if len(self.d) > self.cap:\n"
                "            self.d.popitem(last=False)\n"
            )
        },
    },
    {
        "id": "csv-json",
        "goal": "Create convert.py with csv_to_records(text): parse CSV text with a header row into a list of "
        "dicts. Turn values that are whole numbers into int.",
        "test": tests(
            "from convert import csv_to_records",
            'self.assertEqual(csv_to_records("a,b\\n1,x\\n2,y\\n"), [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}])',
            'self.assertEqual(csv_to_records("n\\n-3\\n"), [{"n": -3}])',
            'self.assertEqual(csv_to_records("q\\n\\"a,b\\"\\n"), [{"q": "a,b"}])',
        ),
        "solution": {
            "convert.py": (
                "import csv\nimport io\n\n\ndef _v(s):\n    try:\n        return int(s)\n"
                "    except ValueError:\n        return s\n\n\ndef csv_to_records(text):\n"
                "    return [{k: _v(v) for k, v in row.items()} for row in csv.DictReader(io.StringIO(text))]\n"
            )
        },
    },
    {
        "id": "isbn",
        "goal": "Create isbn.py with is_valid_isbn10(s). Hyphens are allowed and ignored; the last character "
        "may be X (value 10).",
        "test": tests(
            "from isbn import is_valid_isbn10",
            'self.assertTrue(is_valid_isbn10("0-306-40615-2"))',
            'self.assertTrue(is_valid_isbn10("080442957X"))',
            'self.assertFalse(is_valid_isbn10("0-306-40615-3"))',
            'self.assertFalse(is_valid_isbn10("X123456789"))',
        ),
        "solution": {
            "isbn.py": (
                "def is_valid_isbn10(s):\n    s = s.replace('-', '')\n"
                "    if len(s) != 10 or not s[:9].isdigit() or not (s[9].isdigit() or s[9] == 'X'):\n"
                "        return False\n    vals = [int(c) for c in s[:9]] + [10 if s[9] == 'X' else int(s[9])]\n"
                "    return sum((10 - i) * v for i, v in enumerate(vals)) % 11 == 0\n"
            )
        },
    },
    {
        "id": "rename",
        "goal": "In shapes.py, rename the function calcArea to area (snake case) and update app.py to use it. "
        "Remove the old name.",
        "seed": {
            "shapes.py": "def calcArea(w, h):\n    return w * h\n",
            "app.py": "from shapes import calcArea\n\n\ndef total(rects):\n"
            "    return sum(calcArea(w, h) for w, h in rects)\n",
        },
        "test": tests(
            "import shapes\nfrom app import total",
            "self.assertEqual(shapes.area(2, 3), 6)",
            "self.assertFalse(hasattr(shapes, 'calcArea'))",
            "self.assertEqual(total([(1, 2), (3, 4)]), 14)",
        ),
        "solution": {
            "shapes.py": "def area(w, h):\n    return w * h\n",
            "app.py": "from shapes import area\n\n\ndef total(rects):\n"
            "    return sum(area(w, h) for w, h in rects)\n",
        },
    },
]
