"""文件服务调用入口的归属、内容及限制契约。"""

from io import BytesIO

import pytest
from openpyxl import Workbook

from app.config import get_settings
from app.services import agent_files


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "raw_file_dir", str(tmp_path))


def test_refill_keeps_original_owner_contents_and_read_limits():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Inventory"
    for index in range(1, 206):
        sheet.append([f"PN-{index}", index])
    stream = BytesIO()
    workbook.save(stream)
    workbook.close()
    template = stream.getvalue()
    uploaded = agent_files.save_upload(template, "items.XLSX", "alice")
    fid = uploaded["file_id"]
    assert agent_files.normalized_file_id(f" {fid.upper()} ") == fid
    assert agent_files.inspect_file(fid)["sheets"][0]["n_rows"] == 205
    page = agent_files.read_rows(fid, "Inventory", start_row=2, max_rows=999)
    assert len(page["rows"]) == agent_files._MAX_READ_ROWS == 200
    assert page["rows"][-1] == ["PN-201", "201"]

    generated = agent_files.write_excel(
        fid, "Inventory", [{"row": 1, "col": "B", "value": 12}], "filled", "alice",
    )
    result = generated["file_id"]
    assert result != fid
    assert agent_files.owner_of(result) == agent_files.owner_of(fid) == "alice"
    assert agent_files.get_download(fid)[0].read_bytes() == template
    assert agent_files.get_download(result)[1] == "filled.xlsx"
    assert agent_files.preview(result)["sheets"][0]["rows"][0] == ["PN-1", "12"]
    assert generated["download_url"] == f"/api/agent/files/{result}"


def test_text_extraction_cap_and_shared_error_type():
    source = "行" * 60_001
    fid = agent_files.save_upload(source.encode(), "note.txt", "alice")["file_id"]
    result = agent_files.read_document(fid)
    assert result["content"] == source[:60_000]
    assert result["truncated"] and not result["vision_used"]
    with pytest.raises(agent_files.FileError, match="结构化读取仅限 Excel"):
        agent_files.inspect_file(fid)
    with pytest.raises(agent_files.FileError, match="结构化读取仅限 Excel"):
        agent_files.write_excel(fid, None, [{"row": 1, "col": 1}], None, "alice")
    with pytest.raises(agent_files.FileError, match="不支持旧版"):
        agent_files.save_upload(b"", "note.xls", "alice")
