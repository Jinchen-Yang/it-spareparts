"""D-31 §1–4: public HTTP commands against real PostgreSQL."""
from uuid import uuid4

import pytest

from app.models.dimensions import DimPart
from app.models.maintenance import FMaintenanceLine
from app.models.maintenance_doc_import import MaintenanceRkdReturnLine
from app.models.maintenance_project_operations import MaintenanceProjectOperationAudit
from tests.test_maintenance_return_receipts_api import _client, _wbdd
from tests.test_site_issue_v2_api import _project


def _setup(db, *, qty=10):
    project = _project(db, project_id=str(uuid4()))
    order = _wbdd(db, project=project)
    part = DimPart(pn_std='CAP-PN')
    db.add(part)
    db.flush()
    db.add(FMaintenanceLine(part_id=part.id, raw_line_id=str(uuid4()), order_id=order.id,
                            import_batch_id=order.import_batch_id, qty=qty, is_active=True))
    db.commit()
    client = _client(db, username='capacity-user')
    return project, order, client


def _historical(db, project, order, qty, **extra):
    row = MaintenanceRkdReturnLine(
        rkd_line_id=str(uuid4()), project_id=project.project_id,
        source_order_id=order.raw_order_id if order else None,
        source='manual', head_no='历史合成', source_ref=f'manual:{uuid4()}',
        pn='OTHER-PN', qty=qty, line_status='active', version=1,
        created_by='synthetic', **extra,
    )
    db.add(row)
    db.commit()
    return row


def _base(project):
    return f'/api/maintenance/projects/stable/{project.project_id}'


def _create(client, project, order, qty):
    return client.post(f'{_base(project)}/return-receipts', json={
        'pn': 'NEW-PN', 'qty': qty, 'wbdd_no': order.order_no if order else None,
    })


def test_full_order_hidden_and_direct_create_rejected_without_business_write(db):
    project, order, client = _setup(db)
    _historical(db, project, order, 10)
    candidates = client.get(f'{_base(project)}/return-receipt-demands')
    assert candidates.status_code == 200
    assert candidates.json()['rows'] == []
    response = _create(client, project, order, 1)
    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == 'return_capacity_exceeded'
    assert db.query(MaintenanceRkdReturnLine).count() == 1
    assert db.query(MaintenanceProjectOperationAudit).filter_by(entity_type='return_receipt').count() == 0


def _edit(client, row, **updates):
    return client.patch(f'/api/maintenance/return-receipts/{row.rkd_line_id}', json={
        'version': row.version, 'reason': '核对实收', **updates,
    })


def test_remaining_create_boundary_and_error_shape(db):
    project, order, client = _setup(db)
    _historical(db, project, order, 9)
    candidate = client.get(f'{_base(project)}/return-receipt-demands').json()['rows'][0]
    assert (candidate['demand_qty'], candidate['received_qty'], candidate['remaining_qty']) == (
        '10.000', '9.000', '1.000')
    rejected = _create(client, project, order, 2)
    assert rejected.status_code == 409, rejected.text
    detail = rejected.json()['detail']
    assert detail['details'] == dict(demand_order_id=order.raw_order_id, order_no=order.order_no,
                                     N='10.000', R='9.000', requested='2.000', remaining='1.000')
    assert '最多还能录入 1' in detail['message']
    assert _create(client, project, order, 1).status_code == 201
    assert client.get(f'{_base(project)}/return-receipt-demands').json()['total'] == 0


def test_historical_overage_retained_and_nonincreasing_edits_allowed(db):
    from app.services.maintenance_return_request_summary import summarize_demand_returns
    project, order, client = _setup(db)
    row = _historical(db, project, order, 12)
    summary = summarize_demand_returns(db, source_order_ids=[order.raw_order_id],
                                      allowed_project_ids=[project.project_id])[order.raw_order_id]
    assert (summary.demand_qty, summary.received_qty, summary.over_received_qty) == (10, 12, 2)
    db.commit()
    response = _create(client, project, order, 1)
    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == 'return_capacity_exceeded'
    totals = client.get(f'{_base(project)}/return-receipt-summary').json()
    assert totals['project_total_qty'] == '12.000'
    assert totals['by_demand'][0]['qty'] == '12.000'
    records = client.get(f'{_base(project)}/return-receipts').json()['items']
    assert len(records) == 1
    assert records[0]['receipt_id'] == row.rkd_line_id
    assert records[0]['qty'] == '12.000' and records[0]['version'] == 1
    assert client.get(f'/api/maintenance/return-receipts/{row.rkd_line_id}/audit').json()['items'] == []
    assert _edit(client, row, qty=13).status_code == 409
    response = _edit(client, row, note='保留历史', condition='成品',
                     occurred_at='2026-10-19T02:00:00Z', serial_numbers=[f'SN-{i}' for i in range(12)])
    assert response.status_code == 200, response.text
    db.refresh(row)
    assert row.qty == 12 and row.version == 2
    response = _edit(client, row, qty=11, serial_numbers=[])
    assert response.status_code == 200, response.text
    db.refresh(row)
    response = client.post(f'/api/maintenance/return-receipts/{row.rkd_line_id}/void',
                           json={'version': row.version, 'reason': '核对后作废'})
    assert response.status_code == 200, response.text
    assert client.get(f'{_base(project)}/return-receipt-demands').json()['rows'][0]['remaining_qty'] == '10.000'


def test_edit_preserves_current_order_and_excludes_self(db):
    project, order, client = _setup(db)
    row = _historical(db, project, order, 6)
    _historical(db, project, order, 4)
    candidates = client.get(f'{_base(project)}/return-receipt-demands', params={
        'receipt_id': row.rkd_line_id, 'q': 'no-match',
    }).json()
    assert candidates['total'] == 1
    assert candidates['rows'][0]['is_current'] is True
    assert candidates['rows'][0]['remaining_qty'] == '0.000'
    assert candidates['rows'][0]['max_qty'] == '6.000'
    assert _edit(client, row, qty=7).status_code == 409
    assert _edit(client, row, qty=6, wbdd_no=order.order_no).status_code == 200
    db.refresh(row)
    assert _edit(client, row, qty=5).status_code == 200


def test_linked_increase_to_capacity_after_rejection_keeps_original_version(db):
    project, order, client = _setup(db)
    created = _create(client, project, order, 9)
    assert created.status_code == 201, created.text
    receipt = created.json()
    path = f"/api/maintenance/return-receipts/{receipt['receipt_id']}"
    command = {'version': receipt['version'], 'reason': '核对实收后补足'}

    rejected = client.patch(path, json={**command, 'qty': 11})
    assert rejected.status_code == 409, rejected.text
    assert rejected.json()['detail']['code'] == 'return_capacity_exceeded'
    records = client.get(f'{_base(project)}/return-receipts').json()['items']
    assert len(records) == 1
    assert records[0]['qty'] == '9.000'
    assert records[0]['version'] == receipt['version']
    assert records[0]['source_order_id'] == order.raw_order_id
    assert [item['action'] for item in client.get(f'{path}/audit').json()['items']] == ['create']

    accepted = client.patch(path, json={**command, 'qty': 10})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()['qty'] == '10.000'
    assert accepted.json()['version'] == receipt['version'] + 1
    assert accepted.json()['source_order_id'] == order.raw_order_id
    totals = client.get(f'{_base(project)}/return-receipt-summary').json()
    assert totals['project_total_qty'] == '10.000'
    assert totals['by_demand'][0]['qty'] == '10.000'
    assert client.get(f'{_base(project)}/return-receipt-demands').json()['total'] == 0
    audits = client.get(f'{path}/audit').json()['items']
    assert [item['action'] for item in audits] == ['create', 'update']
    assert audits[1]['before_json']['qty'] == '9.000'
    assert audits[1]['after_json']['qty'] == '10.000'


def test_change_link_checks_target_and_rolls_back_both_sides(db):
    project, order, client = _setup(db)
    target = _wbdd(db, project=project, order_no='WBDD-TARGET', demand_qty=10)
    row = _historical(db, project, order, 3)
    _historical(db, project, target, 9)
    response = _edit(client, row, wbdd_no=target.order_no, qty=2, note='不得半写')
    assert response.status_code == 409, response.text
    db.refresh(row)
    assert row.source_order_id == order.raw_order_id and row.qty == 3 and row.version == 1
    assert row.note is None
    totals = client.get(f'{_base(project)}/return-receipt-summary').json()['by_demand']
    assert {item['source_order_id']: item['qty'] for item in totals} == {
        order.raw_order_id: '3.000', target.raw_order_id: '9.000',
    }
    assert db.query(MaintenanceProjectOperationAudit).filter_by(entity_type='return_receipt').count() == 0
    assert _edit(client, row, wbdd_no=target.order_no, qty=1).status_code == 200


def test_unlinked_independent_but_link_to_full_rejected(db):
    project, order, client = _setup(db)
    _historical(db, project, order, 10)
    created = _create(client, project, None, 50)
    assert created.status_code == 201
    row = db.get(MaintenanceRkdReturnLine, created.json()['receipt_id'])
    assert _edit(client, row, wbdd_no=order.order_no).status_code == 409
    db.refresh(row)
    assert row.source_order_id is None and row.qty == 50
    assert _edit(client, row, qty=60).status_code == 200


def test_formula_ignores_void_lines_and_receipts_null_is_zero_and_all_sources_count(db):
    project, order, client = _setup(db, qty=4)
    part_id = db.query(FMaintenanceLine).filter_by(order_id=order.id).one().part_id
    for qty, active in [(6, True), (None, True), (99, False)]:
        db.add(FMaintenanceLine(raw_line_id=str(uuid4()), order_id=order.id, part_id=part_id,
                                import_batch_id=order.import_batch_id, qty=qty, is_active=active,
                                return_qty=5))
    db.commit()
    _historical(db, project, order, 5, test_result='坏品')
    from tests.test_maintenance_return_metrics import _receipt
    part = db.get(DimPart, part_id)
    _receipt(db, project, part, '4', source='rkd_import', condition='成品',
             source_order_id=order.raw_order_id)
    _receipt(db, project, part, '100', status='voided', source_order_id=order.raw_order_id)
    db.commit()
    candidate = client.get(f'{_base(project)}/return-receipt-demands').json()['rows'][0]
    assert (candidate['demand_qty'], candidate['received_qty'], candidate['remaining_qty']) == ('10.000','9.000','1.000')
    assert _create(client, project, order, 2).status_code == 409
    assert _create(client, project, order, 1).status_code == 201


@pytest.mark.parametrize('qty', [None, 0, -1, 'NaN'])
def test_unknown_base_denies_increase_but_allows_same_owner_decrease_and_note(db, qty):
    project, order, client = _setup(db, qty=qty)
    row = _historical(db, project, order, 3)
    result = _create(client, project, order, 1)
    assert result.status_code == 409, result.text
    assert result.json()['detail']['code'] == 'return_capacity_unknown'
    assert _edit(client, row, note='待核对').status_code == 200
    db.refresh(row)
    assert _edit(client, row, qty=2).status_code == 200
    assert client.get(f'{_base(project)}/return-receipt-demands').json()['total'] == 0


def test_ownership_anomaly_blocks_new_occupancy_without_leaking_foreign_qty(db):
    project, order, client = _setup(db)
    other = _project(db, project_id=str(uuid4()))
    _historical(db, other, order, 1)
    response = _create(client, project, order, 1)
    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'return_capacity_unknown'
    assert response.json()['detail']['details']['R'] is None
    assert client.get(f'{_base(project)}/return-receipt-demands').json()['total'] == 0


def test_full_capacity_idempotent_replay_remains_successful(db):
    project, order, client = _setup(db, qty=1)
    payload = {'pn':'PN', 'qty':1, 'wbdd_no':order.order_no, 'idempotency_key':'retry-full'}
    first = client.post(f'{_base(project)}/return-receipts', json=payload)
    assert first.status_code == 201
    second = client.post(f'{_base(project)}/return-receipts', json=payload)
    assert second.status_code == 201 and second.json()['replayed'] is True
    assert second.json()['receipt_id'] == first.json()['receipt_id']
    assert db.query(MaintenanceRkdReturnLine).count() == 1


@pytest.mark.parametrize("visible", [True, False])
def test_filtered_edit_keeps_current_address_and_capacity_by_stable_order_id(db, visible):
    project, order, _ = _setup(db)
    other = _wbdd(db, project=project, order_no=order.order_no, demand_qty=4)
    order.receiver_address = '东区一号仓'
    other.receiver_address = '西区二号仓'
    receipt = _historical(db, project, order, 3, return_type='unused')
    client = _client(db, username='check-address', role='boss',
                     permissions={'page_maintenance': True, 'data_customer': visible})
    # 搜索只命中同号的另一张单，当前关联须经历史补回路径取回。
    response = client.get(f'{_base(project)}/return-receipt-demands', params={
        'q': other.raw_order_id, 'receipt_id': receipt.rkd_line_id,
    })
    assert response.status_code == 200, response.text
    candidates = {item['source_order_id']: item for item in response.json()['rows']}
    assert set(candidates) == {order.raw_order_id, other.raw_order_id}
    assert all(item['duplicate_order_no'] for item in candidates.values())
    current, match = candidates[order.raw_order_id], candidates[other.raw_order_id]
    assert current['is_current'] and current['max_qty'] == '10.000'
    assert not match['is_current'] and match['max_qty'] == '4.000'
    assert current['receiver_address'] == ('东区一号仓' if visible else None)
    assert match['receiver_address'] == ('西区二号仓' if visible else None)


def test_resolve_same_number_by_project_then_stable_id_for_create_and_edit(db):
    project, order, client = _setup(db)
    other = _project(db, project_id=str(uuid4()))
    foreign = _wbdd(db, project=other, order_no=order.order_no, demand_qty=12)
    created = _create(client, project, order, 1)
    assert created.status_code == 201, created.text
    assert created.json()['source_order_id'] == order.raw_order_id
    second = _wbdd(db, project=project, order_no=order.order_no, demand_qty=4)
    assert _create(client, project, order, 1).status_code == 422
    candidates = client.get(f'{_base(project)}/return-receipt-demands').json()['rows']
    assert all(item['duplicate_order_no'] for item in candidates)
    body = {'pn': 'PN', 'qty': 2, 'wbdd_no': order.order_no}
    url = f'{_base(project)}/return-receipts'
    assert client.post(url, json={**body, 'source_order_id': foreign.raw_order_id}).status_code == 422
    created = client.post(url, json={**body, 'source_order_id': second.raw_order_id})
    assert created.status_code == 201 and created.json()['source_order_id'] == second.raw_order_id
    row = db.get(MaintenanceRkdReturnLine, created.json()['receipt_id'])
    assert _edit(client, row, source_order_id=order.raw_order_id, wbdd_no='wrong').status_code == 422
    changed = _edit(client, row, source_order_id=order.raw_order_id, wbdd_no=order.order_no)
    assert changed.status_code == 200 and changed.json()['source_order_id'] == order.raw_order_id


def test_same_number_flag_uses_effective_project_before_pn_or_search_filtering(db):
    project, order, client = _setup(db)
    part_id = db.query(DimPart).filter_by(pn_std='CAP-PN').one().id
    other = _project(db, project_id=str(uuid4()))
    _wbdd(db, project=other, order_no=order.order_no, demand_qty=6)
    url = f'{_base(project)}/return-receipt-demands'
    assert not client.get(url, params={'part_id': part_id}).json()['rows'][0]['duplicate_order_no']
    second = _wbdd(db, project=project, order_no=order.order_no, demand_qty=5)
    _historical(db, project, second, 5)
    for filters in ({'part_id': part_id}, {'q': 'CAP-PN'}, {'page_size': 1}):
        result = client.get(url, params=filters).json()
        assert result['total'] == 1 and result['rows'][0]['source_order_id'] == order.raw_order_id
        assert result['rows'][0]['duplicate_order_no']
    second.data_status = '已取消'
    db.commit()
    assert not client.get(url, params={'q': 'CAP-PN'}).json()['rows'][0]['duplicate_order_no']


def test_stale_receipts_filter_as_unassigned_and_transfer_directly_with_capacity(db):
    target, order, client = _setup(db)
    order.receiver_address = '目标项目收货点'
    source = _project(db, project_id=str(uuid4()))
    _historical(db, target, order, 6)
    row = _historical(db, source, order, 3)
    second = _historical(db, source, order, 2)
    summary = client.get(f'{_base(source)}/return-receipt-summary').json()
    assert summary['unassigned_qty'] == '5.000' and summary['by_demand'] == []
    url = f'{_base(source)}/return-receipts'
    assert client.get(url, params={'source_order_id': order.raw_order_id}).json()['total'] == 0
    focused = client.get(url, params={'unassigned': True, 'receipt_id': row.rkd_line_id}).json()
    assert focused['total'] == 1 and focused['items'][0]['receipt_id'] == row.rkd_line_id
    assert focused['items'][0]['association_invalid'] and focused['items'][0]['order_no'] is None
    saved = _edit(client, row, note='仅修正备注', wbdd_no=None).json()
    assert saved['order_no'] is None and saved['source_order_id'] == order.raw_order_id
    db.refresh(row)
    query = {'receipt_id': row.rkd_line_id}
    assert client.get(f'{_base(source)}/return-receipt-demands', params=query).json()['rows'] == []
    assert client.get(f'{_base(target)}/return-receipts', params=query).json()['total'] == 0
    demands = f'{_base(target)}/return-receipt-demands'
    assert client.get(demands, params=query).status_code == 404
    query['transfer_from_project_id'] = source.project_id
    candidates = client.get(demands, params=query).json()['rows']
    assert candidates[0]['receiver_address'] == '目标项目收货点'
    assert candidates[0]['max_qty'] == '3.000' and not candidates[0]['is_current']
    move = dict(project_id=target.project_id, source_order_id=order.raw_order_id)
    assert _edit(client, row, **move, qty=4).status_code == 409
    assert _edit(client, row, **move).status_code == 200
    assert _edit(client, second, **move).status_code == 409
    assert _edit(client, second, **move, qty=1).status_code == 200
    assert client.get(f'{_base(source)}/return-receipt-summary').json()['project_total_qty'] == '0.000'
    assert client.get(f'{_base(target)}/return-receipt-summary').json()['project_total_qty'] == '10.000'


def test_review_transfer_by_id_recomputes_the_selected_order_without_changing_quantity(db):
    from tests.test_maintenance_demand_safe_delete import _admin_client

    target, original, _ = _setup(db)
    source = _project(db, project_id=str(uuid4()))
    selected = _wbdd(db, project=target, order_no=original.order_no, demand_qty=4)
    original.receiver_address = '东区一号仓'
    selected.receiver_address = '西区二号仓'
    row = _historical(db, source, original, '1.500', review_required=True)
    client = _admin_client(db)
    progress = f'/api/maintenance/boss-board/projects/{target.project_id}'
    assert client.get(progress).json()['quantity_summary']['ownership_conflicts'] == 1
    url = f'{_base(target)}/return-receipt-demands'
    options = client.get(url, params={
        'transfer_from_project_id': source.project_id, 'receipt_id': row.rkd_line_id,
    }).json()['rows']
    assert {item['source_order_id']: item['receiver_address'] for item in options} == {
        original.raw_order_id: '东区一号仓', selected.raw_order_id: '西区二号仓',
    }
    response = _edit(client, row, project_id=target.project_id, wbdd_no=selected.order_no,
                     source_order_id=selected.raw_order_id, return_type='unused', confirm_qty=True)
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved['source_order_id'] == selected.raw_order_id and not saved['review_required']
    assert saved['qty'] == '1.500' and saved['return_type'] == 'unused'
    summary = client.get(progress).json()['quantity_summary']
    assert summary['ownership_conflicts'] == 0 and summary['unused_qty'] == '1.500'
    remaining = {item['source_order_id']: item['remaining_qty'] for item in client.get(url).json()['rows']}
    assert remaining == {original.raw_order_id: '10.000', selected.raw_order_id: '2.500'}


def test_transfer_excludes_only_this_receipt_for_an_increase_or_invalid_quantity(db):
    target, order, client = _setup(db)
    source = _project(db, project_id=str(uuid4()))
    _historical(db, target, order, 5)
    row = _historical(db, source, order, 'NaN', review_required=True)
    second = _historical(db, source, order, 3)
    move = dict(project_id=target.project_id, source_order_id=order.raw_order_id)
    demands = f'{_base(target)}/return-receipt-demands'
    query = dict(transfer_from_project_id=source.project_id, receipt_id=row.rkd_line_id)
    assert client.get(demands, params=query).json()['rows'] == []
    assert _edit(client, row, **move, qty=1).status_code == 409
    assert _edit(client, second, **move, qty=2).status_code == 200
    assert client.get(demands, params=query).json()['rows'][0]['max_qty'] == '3.000'
    assert _edit(client, row, **move, qty=4).status_code == 409
    assert _edit(client, row, **move, qty=3).status_code == 200


def test_last_transfer_can_increase_within_target_capacity(db):
    target, order, client = _setup(db)
    source = _project(db, project_id=str(uuid4()))
    _historical(db, target, order, 6)
    row = _historical(db, source, order, 3)
    demands = f'{_base(target)}/return-receipt-demands'
    query = dict(transfer_from_project_id=source.project_id, receipt_id=row.rkd_line_id)
    assert client.get(demands, params=query).json()['rows'][0]['max_qty'] == '4.000'
    move = dict(project_id=target.project_id, source_order_id=order.raw_order_id)
    assert _edit(client, row, **move, qty=5).status_code == 409
    assert _edit(client, row, **move, qty=4).status_code == 200


def test_review_preserves_fraction_requires_explicit_confirmation_and_audits(db):
    project, order, client = _setup(db)
    row = _historical(db, project, order, '1.375', review_required=True)
    assert _edit(client, row, note='仅备注').json()['review_required']
    db.refresh(row)
    assert _edit(client, row, confirm_qty=True, qty=1).status_code == 422
    confirmed = _edit(client, row, confirm_qty=True)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['qty'] == '1.375' and not confirmed.json()['review_required']
    saved = client.get(f'{_base(project)}/return-receipts', params={'receipt_id': row.rkd_line_id}).json()
    assert saved['items'][0]['qty'] == '1.375' and not saved['items'][0]['review_required']
    db.refresh(row)
    assert _edit(client, row, confirm_qty=True).status_code == 422
    history = client.get(f'/api/maintenance/return-receipts/{row.rkd_line_id}/audit').json()['items']
    assert history[-1]['before_json']['review_required'] and not history[-1]['after_json']['review_required']
    assert history[-1]['before_json']['qty'] == history[-1]['after_json']['qty'] == '1.375'
    assert history[-1]['reason'] == '核对实收' and history[-1]['operated_by'] == 'capacity-user'


def test_review_can_retain_a_historic_part_after_it_was_renamed(db):
    project, order, client = _setup(db)
    part = db.query(DimPart).filter_by(pn_std='CAP-PN').one()
    row = _historical(db, project, order, '1.375', review_required=True, part_id=part.id)
    # Historical PN no longer matches the current part. Re-selection still
    # validates the pair, while reviewing the receipt need not change it.
    assert _edit(client, row, pn=row.pn, part_id=part.id, confirm_qty=True).status_code == 422
    reviewed = _edit(client, row, confirm_qty=True, return_type='replaced')
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()['pn'] == 'OTHER-PN' and reviewed.json()['part_id'] == part.id
    assert reviewed.json()['return_type'] == 'replaced' and not reviewed.json()['review_required']


def test_nonfinite_history_summary_and_correction_rechecks_other_receipts(db):
    project, order, client = _setup(db)
    _historical(db, project, order, 7)
    row = _historical(db, project, order, 'NaN', review_required=True)
    url = f'{_base(project)}/return-receipt-summary'
    totals = client.get(url).json()
    assert totals['project_total_qty'] is None and totals['by_demand'][0]['qty'] is None
    assert _edit(client, row, confirm_qty=True).status_code == 422
    assert _edit(client, row, serial_numbers=['S1']).status_code == 422
    assert _edit(client, row, qty=4).status_code == 409
    corrected = _edit(client, row, qty=3)
    assert corrected.status_code == 200 and not corrected.json()['review_required']
    assert client.get(url).json()['project_total_qty'] == '10.000'


def test_receipt_with_blank_order_number_uses_stable_link_and_capacity(db):
    project, order, client = _setup(db)
    order.order_no = ''
    db.commit()
    url = f'{_base(project)}/return-receipts'
    body = {'pn': 'PN', 'qty': 10, 'source_order_id': order.raw_order_id}
    created = client.post(url, json=body)
    assert created.status_code == 201, created.text
    item = client.get(url).json()['items'][0]
    assert item['source_order_id'] == order.raw_order_id and not item['association_invalid']
    assert client.get(url, params={'unassigned': True}).json()['total'] == 0
    assert client.post(url, json=body).status_code == 409
    assert client.post(url, json={**body, 'source_order_id': '   '}).status_code == 422
    row = db.get(MaintenanceRkdReturnLine, created.json()['receipt_id'])
    assert _edit(client, row, source_order_id='   ').status_code == 422


def test_candidate_filters_before_pagination_and_keeps_site_issue_query(db):
    from app.api.maintenance_project_operations import stable_site_issue_router
    project, order, client = _setup(db)
    _historical(db, project, order, 10)
    available = _wbdd(db, project=project, order_no='Z-AVAILABLE', demand_qty=2)
    response = client.get(f'{_base(project)}/return-receipt-demands', params={'page_size':1})
    assert response.json()['total'] == 1
    assert response.json()['rows'][0]['source_order_id'] == available.raw_order_id
    client.app.include_router(stable_site_issue_router, prefix='/api')
    response = client.get(f'/api/maintenance/site-issues/projects/{project.project_id}/demand-candidates')
    assert response.status_code == 200, response.text
    assert order.raw_order_id in {item['source_order_id'] for item in response.json()['rows']}


def test_edit_context_cannot_use_another_projects_receipt(db):
    project, order, client = _setup(db)
    other = _project(db, project_id=str(uuid4()))
    row = _historical(db, other, None, 20)
    response = client.get(f'{_base(project)}/return-receipt-demands', params={'receipt_id':row.rkd_line_id})
    assert response.status_code == 404


def test_two_real_connections_compete_for_last_unit(db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import text
    from app.db import SessionLocal
    from app.services import maintenance_return_receipts as receipts
    project, order, client = _setup(db)
    _historical(db, project, order, 9)
    project_id, order_no = project.project_id, order.order_no
    db.commit()
    barrier = Barrier(2)
    def submit():
        with SessionLocal() as session:
            pid = session.scalar(text('SELECT pg_backend_pid()'))
            session.execute(text("SET LOCAL lock_timeout='10s'"))
            barrier.wait(timeout=10)
            try:
                receipts.register_receipt(session, project_id=project_id, wbdd_no=order_no,
                                          pn='CONCURRENT', qty=1, operated_by='synthetic')
                session.commit()
                return pid, 'ok'
            except receipts.ReturnReceiptCapacityConflict as exc:
                session.rollback()
                return pid, exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        results = [f.result(timeout=20) for f in futures]
    assert len({pid for pid, _ in results}) == 2
    assert sorted(outcome for _, outcome in results) == ['ok', 'return_capacity_exceeded']
    assert client.get(f'{_base(project)}/return-receipt-summary').json()['project_total_qty'] == '10.000'
    assert db.query(MaintenanceProjectOperationAudit).filter_by(entity_type='return_receipt').count() == 1


def test_edit_current_order_is_first_page_even_after_assignment_disappears(db):
    from app.models.maintenance_source_assignment import MaintenanceSourceOrderAssignment
    project, order, client = _setup(db)
    order.receiver_address = '已移出项目的收货地址'
    row = _historical(db, project, order, 5)
    _wbdd(db, project=project, order_no='AAA-FIRST', demand_qty=10)
    assignment = db.query(MaintenanceSourceOrderAssignment).filter_by(
        source_order_id=order.raw_order_id, is_active=True).one()
    from datetime import UTC, datetime
    assignment.is_active = False
    assignment.version += 1
    assignment.archived_by = 'synthetic'
    assignment.archived_at = datetime.now(UTC)
    db.commit()
    response = client.get(f'{_base(project)}/return-receipt-demands', params={
        'receipt_id': row.rkd_line_id, 'page_size': 1,
    })
    assert response.status_code == 200, response.text
    current = response.json()['rows'][0]
    assert current['source_order_id'] == order.raw_order_id and current['is_current']
    assert current['receiver_address'] is None
    assert current['received_qty'] is None
    assert current['max_qty'] == '5.000'
    assert _edit(client, row, qty=4, wbdd_no=order.order_no).status_code == 200
    db.refresh(row)
    assert _edit(client, row, qty=6).status_code == 409


def test_nonfinite_historical_receipt_is_unknown_and_never_turns_into_capacity(db):
    from app.services.maintenance_return_request_summary import summarize_demand_returns
    project, order, client = _setup(db)
    row = _historical(db, project, order, 'NaN')
    summaries = summarize_demand_returns(db, source_order_ids=[order.raw_order_id],
                                         allowed_project_ids=[project.project_id])
    summary = summaries[order.raw_order_id]
    assert summary.basis_state == 'incomplete' and summary.received_qty is None
    assert 'invalid_receipt_qty' in summary.reason_codes
    db.commit()
    response = _create(client, project, order, 1)
    assert response.status_code == 409 and response.json()['detail']['code'] == 'return_capacity_unknown'
    assert client.get(f'{_base(project)}/return-receipt-demands').json()['total'] == 0
    current = client.get(f'{_base(project)}/return-receipt-demands', params={'receipt_id':row.rkd_line_id})
    assert current.status_code == 200 and current.json()['rows'][0]['max_qty'] is None
    assert _edit(client, row, note='历史非法数量待核对').status_code == 200
    db.refresh(row)
    response = client.post(f'/api/maintenance/return-receipts/{row.rkd_line_id}/void',
                           json={'version':row.version, 'reason':'核实后作废'})
    assert response.status_code == 200


@pytest.mark.parametrize('missing', ['inactive', 'unnumbered'])
def test_legacy_hidden_demand_number_does_not_detach_the_original_order(db, missing):
    project, order, client = _setup(db)
    row = _historical(db, project, order, 2)
    if missing == 'inactive':
        order.data_status = '已取消'
    else:
        order.order_no = ''
    db.commit()
    response = _edit(client, row, wbdd_no=None, note='旧版仅改备注')
    assert response.status_code == 200
    db.refresh(row)
    assert row.source_order_id == order.raw_order_id
    assert _edit(client, row, source_order_id=None, wbdd_no=None).status_code == 200
    db.refresh(row)
    assert row.source_order_id is None


@pytest.mark.parametrize("action", ["update", "void"])
def test_busy_repair_part_returns_conflict_and_allows_retry(db, action):
    from app.services.maintenance_repair import lock_parts

    project, order, client = _setup(db)
    part = db.query(DimPart).filter_by(pn_std='CAP-PN').one()
    row = _historical(db, project, order, 2, part_id=part.id)

    def submit():
        if action == 'update':
            return _edit(client, row, return_type='unused')
        return client.post(f'/api/maintenance/return-receipts/{row.rkd_line_id}/void',
                           json={'version': row.version, 'reason': '核实后作废'})

    lock_parts(db, [part.id])
    try:
        busy = submit()
        assert busy.status_code == 409, busy.text
    finally:
        db.rollback()
    db.refresh(row)
    assert row.version == 1 and row.return_type is None and row.line_status == 'active'
    assert submit().status_code == 200


@pytest.mark.parametrize('action', ['create', 'update', 'void'])
def test_receipt_rechecks_login_after_project_lock(db, monkeypatch, action):
    from app.db import SessionLocal
    from app.models.system import SysUser
    from app.services import maintenance_return_receipts as receipts

    project, order, client = _setup(db)
    row = _historical(db, project, order, 2)
    original = receipts.lock_receipt_projects

    def expire_login(session, project_ids):
        original(session, project_ids)
        monkeypatch.setattr(receipts, "lock_receipt_projects", original)
        with SessionLocal() as updating:
            user = updating.query(SysUser).filter_by(username='capacity-user').one()
            user.token_version += 1
            updating.commit()

    monkeypatch.setattr(receipts, "lock_receipt_projects", expire_login)
    if action == 'create':
        result = _create(client, project, order, 1)
    elif action == 'update':
        result = _edit(client, row, return_type='unused')
    else:
        result = client.post(f'/api/maintenance/return-receipts/{row.rkd_line_id}/void',
                             json={'version': 1, 'reason': '核实后作废'})
    assert result.status_code == 401, result.text
    db.refresh(row)
    assert db.query(MaintenanceRkdReturnLine).count() == 1
    assert row.version == 1 and row.return_type is None and row.line_status == 'active'


def test_invalid_existing_link_allows_note_but_blocks_increase_and_relink(db):
    project, order, client = _setup(db)
    row = _historical(db, project, order, 3)
    order.data_status = '已取消'
    db.commit()
    # D-31 §3: keep the historical identity; a remark adds no occupancy.
    response = _edit(client, row, note='原单失效，保留实收凭据')
    assert response.status_code == 200, response.text
    db.refresh(row)
    previous_version = row.version
    response = _edit(client, row, qty=4)
    assert response.status_code == 409, response.text
    assert response.json()['detail']['code'] == 'return_capacity_unknown'
    unlinked = _historical(db, project, None, 1)
    response = _edit(client, unlinked, wbdd_no=order.order_no)
    assert response.status_code == 422, response.text
    assert '已失效' in response.json()['detail']
    db.refresh(row)
    db.refresh(unlinked)
    assert row.source_order_id == order.raw_order_id and row.qty == 3
    assert row.version == previous_version and unlinked.source_order_id is None
