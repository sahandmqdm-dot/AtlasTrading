import zipfile
from scripts.android.inspect_orderbook_archive import inspect


def test_inspector_samples_csv_without_importing(tmp_path):
    path = tmp_path / "depth.csv"
    path.write_text("timestamp,symbol,side,price,quantity\n1,BTCUSDT,bid,99,1\n", encoding="utf-8")
    result = inspect(path, 2)
    assert result["container"] == "text"
    assert result["sample"][0].startswith("timestamp,")
    assert len(result["sample"]) == 2


def test_inspector_lists_zip_and_samples_one_csv(tmp_path):
    path = tmp_path / "depth.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("depth.csv", "timestamp,symbol,side,price,quantity\n1,BTCUSDT,bid,99,1\n")
        archive.writestr("README.txt", "metadata")
    result = inspect(path, 2)
    assert result["container"] == "zip"
    assert {item["name"] for item in result["members"]} == {"depth.csv", "README.txt"}
    assert result["sample"][0].startswith("timestamp,")
