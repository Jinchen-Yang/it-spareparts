"""导出回归：真实零件值、公式文本与稳定的字节序分页。"""

import csv
import io

from sqlalchemy import event

from app.models import PN, SKU


def _add_product(session, actor_id, name, *, description="说明"):
    pn = PN(pn_norm=name, pn_display=name, created_by=actor_id)
    pn.skus = [SKU(grade=grade, title=name, description=description) for grade in ("good", "bad")]
    session.add(pn)


def test_export_escapes_formula_shapes_and_preserves_real_part_values(
    login_client, postgres_database, users
):
    values = [
        ("-48V", "-48V"),
        ("+5V", "+5V"),
        ("-12.5", "-12.5"),
        ("+12.5", "+12.5"),
        ("-PN123", "-PN123"),
        ("-PN-123", "-PN-123"),
        ("=SUM(1,2)", "'=SUM(1,2)"),
        ("@SUM(1,2)", "'@SUM(1,2)"),
        ("+SUM(1,2)", "'+SUM(1,2)"),
        ("-SUM(1,2)", "'-SUM(1,2)"),
        ("+A1+B1", "'+A1+B1"),
        ("-A1-B1", "'-A1-B1"),
        ("+cmd|' /C calc'!A0", "'+cmd|' /C calc'!A0"),
        ("  =SUM(1,2)", "'  =SUM(1,2)"),
        ("  +SUM(1,2)", "'  +SUM(1,2)"),
        ("  -PN123", "  -PN123"),
        ("+ 5V", "+ 5V"),
        ("\t-PN123", "'\t-PN123"),
        ("\r-PN123", "'\r-PN123"),
        ("\n-PN123", "'\n-PN123"),
    ]
    with postgres_database.sessions.begin() as session:
        for index, (raw, _) in enumerate(values):
            _add_product(session, users["admin"].id, f"CSV-{index:02}", description=raw)
        for name in ("-PN123", "-48V", "+5V", "-PN(REV)", "-A1+B1"):
            _add_product(session, users["admin"].id, name)
    response = login_client().get("/api/exports/stock.csv")
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))[1:]
    by_pn = {row[0]: row for row in rows}
    for index, (_, expected) in enumerate(values):
        assert by_pn[f"CSV-{index:02}"][6] == expected
    for name in ("-PN123", "-48V", "+5V", "-PN(REV)", "-A1+B1"):
        assert name in by_pn


def test_export_keyset_uses_c_collation_for_order_and_cursor(
    login_client, postgres_database, users
):
    names = [f"PN-{index:03}" for index in range(203)] + ["PN_000", "PN.000", "PN中"]
    with postgres_database.sessions.begin() as session:
        for name in reversed(names):
            _add_product(session, users["admin"].id, name)
    reads = []

    def capture(connection, cursor, statement, parameters, context, many):
        if statement.lstrip().upper().startswith("SELECT") and "FROM pn" in statement:
            reads.append(statement)

    client = login_client()
    event.listen(postgres_database.engine, "before_cursor_execute", capture)
    try:
        response = client.get("/api/exports/stock.csv")
    finally:
        event.remove(postgres_database.engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))[1:]
    assert [row[0] for row in rows] == [
        name for name in sorted(names, key=lambda value: value.encode("utf-8")) for _ in range(2)
    ]
    assert len(reads) >= 2
    assert all('ORDER BY pn.pn_norm COLLATE "C"' in query for query in reads)
    assert any('(pn.pn_norm COLLATE "C") >' in query for query in reads[1:])
