import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from source.tools import ToolContext, default_registry
from source.tools import data_analysis as da


class AnalysisTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ctx = ToolContext(allowed_root=self.root)
        self.path = self.root / "data.csv"
        self.path.write_text('\ufeffcity,x,y\r\n"Hà, Nội",1,4\r\n\r\nB,,foo\r\n"Hà, Nội",3,2\r\n"two\r\nlines",5,0\r\n')

    async def call(self, name, **args):
        return json.loads(await default_registry.execute(name, {"path": "data.csv", **args}, self.ctx))

    async def test_access_and_schema(self):
        names = {t["function"]["name"] for t in default_registry.openai_schemas(ToolContext())}
        for name in ("csv_preview", "csv_profile", "csv_group_agg", "csv_pearson"):
            self.assertNotIn(name, names)
            self.assertNotIn("allowed_root", default_registry.get_spec(name)["parameters"]["properties"])
        (self.root / "link.csv").symlink_to(self.root.parent / "outside.csv")
        for path in ("../outside.csv", "/tmp/data.csv", ".hidden.csv", "link.csv"):
            self.assertEqual((await self.call("csv_profile", path=path))["code"], 403)
        for args in (dict(limit=21), dict(columns=["z"]), dict(columns=["x", "x"]),
                     dict(allowed_root="/"), dict(path="data.txt"), dict(offset=-1)):
            self.assertEqual((await self.call("csv_preview", **args))["code"], 400)

    async def test_preview(self):
        out = await self.call("csv_preview", columns=["x", "city"], offset=2, limit=1)
        self.assertEqual(out["rows"], [["3", "Hà, Nội"]])
        self.assertTrue(out["has_more"])
        out = await self.call("csv_preview", offset=3)
        self.assertEqual(out["rows"][0][0], "two\nlines")
        self.assertFalse(out["has_more"])

    async def test_profile_and_pairs(self):
        out = await self.call("csv_profile")
        self.assertEqual(out["rows"], 4)
        self.assertEqual(out["columns"]["x"], dict(kind="numeric", missing=1, numeric=3,
                         non_numeric=0, min=1, max=5, mean=3, sample_std=2))
        self.assertEqual(out["columns"]["y"]["kind"], "mixed")
        pairs = await self.call("csv_pearson", x="x", y="y")
        self.assertEqual(pairs["n"], 3)
        self.assertEqual(pairs["skipped"], 1)
        self.assertAlmostEqual(pairs["r"], -1)
        self.path.write_text("x,y\n1,3\n1,4\n")
        self.assertIsNone((await self.call("csv_pearson", x="x", y="y"))["r"])

    async def test_aggregation(self):
        out = await self.call("csv_group_agg", group_by="city", value="x", limit=2)
        self.assertEqual(out["group_count"], 3)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["groups"][0], dict(key="Hà, Nội", n=2, count=2, sum=4, mean=2, min=1, max=3))
        self.assertIsNone(out["groups"][1]["sum"])
        self.assertEqual((await self.call("csv_group_agg", group_by="city", value="y"))["code"], 400)

    async def test_errors(self):
        for content in ("", "x,x\n", "x,y\n1\n", 'x,y\n"oops', "x,y\n1,2,3"):
            self.path.write_text(content)
            self.assertEqual((await self.call("csv_profile"))["code"], 400)
        self.path.write_bytes(b"x,y\n1,\xff")
        self.assertEqual((await self.call("csv_preview"))["code"], 400)

    async def test_auto_dispatch_and_fallback(self):
        self.path.write_text("city,x\n" + "A,2\n" * 70000)
        with patch.object(da, "GO_BINARY", self.root / "missing"):
            result = await self.call("csv_group_agg", group_by="city", value="x")
        self.assertEqual(result["engine"], "python")
        self.assertEqual(result["groups"][0]["sum"], 140000)
        if da.GO_BINARY.is_file():
            native = await self.call("csv_group_agg", group_by="city", value="x")
            self.assertEqual(native["engine"], "go")
            self.assertEqual(native["groups"], result["groups"])

    @unittest.skipUnless(da.GO_BINARY.is_file(), "build Go helper for parity checks")
    async def test_backend_parity(self):
        (self.root / "data.tsv").write_text("city\tx\nA\t-0.25\nB\t\nA\t1e2\n")
        for path in ("data.csv", "data.tsv"):
            for value in (None, "x"):
                args = dict(path=path, group_by="city", value=value, limit=2)
                with patch.object(da, "GO_THRESHOLD", 0):
                    native = await self.call("csv_group_agg", **args)
                python = await self.call("csv_group_agg", **args)
                self.assertEqual(native.pop("engine"), "go")
                self.assertEqual(python.pop("engine"), "python")
                self.assertEqual(native, python)
        for invalid in ("NaN", "1_2", "Inf", "1e999", "0x1p2"):
            self.path.write_text(f"city,x\nA,{invalid}\n")
            for threshold in (0, 1000):
                with patch.object(da, "GO_THRESHOLD", threshold):
                    out = await self.call("csv_group_agg", group_by="city", value="x")
                    self.assertEqual(out["code"], 400)
