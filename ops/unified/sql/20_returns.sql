-- D-0085. Optional, opt-in installation only. Run after both migrations, before runtime grants.
-- Existing handoffs retain their capacity reservations even if the HTTP feature is later turned off.
\set ON_ERROR_STOP on
BEGIN;
SET LOCAL search_path TO pg_catalog;

-- The old and current repair paths both read v_repair_receipt_deductions.
-- Keep the unmodified amounts separately so a handoff is never deducted twice.
SET LOCAL ROLE itsp_owner;
CREATE OR REPLACE VIEW public.v_repair_only_deductions AS
WITH legacy AS (
    SELECT s.receipt_id, sum(s.qty)::bigint AS legacy_qty
    FROM public.maintenance_repair_record_source s
    JOIN public.maintenance_repair_record r ON r.record_id=s.record_id AND r.status='active'
    GROUP BY s.receipt_id
), reserved AS (
    -- D-0089. Only existing reservations consume capacity. Referenced order quantities can exceed it.
    SELECT source_receipt_id AS receipt_id, sum(source_reserved_qty)::bigint AS order_qty
    FROM public.maintenance_repair_order_line WHERE source_receipt_id IS NOT NULL AND source_reserved_qty>0
    GROUP BY source_receipt_id
)
SELECT receipt_id, coalesce(legacy_qty,0)::bigint AS legacy_qty,
       coalesce(order_qty,0)::bigint AS order_qty
FROM legacy FULL JOIN reserved USING (receipt_id);
GRANT SELECT ON public.v_repair_only_deductions TO unified_owner;
GRANT SELECT (rkd_line_id, project_id, version, part_id, pn, test_result, qty, line_status,
              return_type, receipt_kind, review_required, source, head_row_id, batch_id),
      REFERENCES (rkd_line_id), UPDATE (rkd_line_id)
    ON public.maintenance_rkd_return_line TO unified_owner;
-- Row locking needs UPDATE on at least one column. Neither login inherits these rights.
GRANT SELECT (id,pn_std,status), REFERENCES (id), UPDATE (id) ON public.dim_part TO unified_owner;
GRANT SELECT (project_id,is_active) ON public.maintenance_project TO unified_owner;
GRANT SELECT (batch_id,status,doc_type) ON public.maintenance_doc_import_batch TO unified_owner;
GRANT SELECT (batch_id,row_id,data_status) ON public.maintenance_doc_head_row TO unified_owner;
RESET ROLE;

SET LOCAL ROLE unified_owner;
CREATE TABLE IF NOT EXISTS unified.return_handoffs (
    handoff_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    receipt_id varchar(36) NOT NULL REFERENCES public.maintenance_rkd_return_line(rkd_line_id),
    project_id varchar(36) NOT NULL,
    source_version integer NOT NULL CHECK (source_version > 0),
    part_id integer NOT NULL REFERENCES public.dim_part(id),
    pn text NOT NULL CHECK (btrim(pn) <> ''),
    condition text,
    qty bigint NOT NULL CHECK (qty > 0),
    received_qty bigint NOT NULL DEFAULT 0 CHECK (received_qty BETWEEN 0 AND qty),
    status text NOT NULL DEFAULT 'pending',
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    held_qty bigint GENERATED ALWAYS AS
        (CASE WHEN status IN ('pending','partial') THEN qty ELSE received_qty END) STORED,
    CHECK ((status IN ('pending','withdrawn') AND received_qty=0)
        OR (status='partial' AND received_qty>0 AND received_qty<qty)
        OR (status='received' AND received_qty=qty)
        OR (status='rejected' AND received_qty<qty))
);
CREATE INDEX IF NOT EXISTS ix_return_source ON unified.return_handoffs(receipt_id);
CREATE INDEX IF NOT EXISTS ix_return_status ON unified.return_handoffs(status,created_at,handoff_id);

-- Identity, request and immutable response belong to the private event log.
-- Never expose the originating project, receipt, operator or key to the other company.
CREATE TABLE IF NOT EXISTS unified.return_events (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    handoff_id uuid NOT NULL REFERENCES unified.return_handoffs(handoff_id),
    side text NOT NULL CHECK (side IN ('itsp','shop')),
    action text NOT NULL CHECK (action IN ('send','withdraw','receive','reject')),
    actor text NOT NULL,
    request_key text NOT NULL,
    request jsonb NOT NULL,
    response jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (side,request_key)
);
CREATE INDEX IF NOT EXISTS ix_return_history ON unified.return_events(handoff_id,created_at);

CREATE OR REPLACE VIEW unified.shop_return_handoffs WITH (security_barrier=true) AS
SELECT handoff_id,part_id::bigint AS part_id,pn,condition,qty,received_qty,
       held_qty-received_qty AS remaining_qty,status,version,created_at,updated_at
FROM unified.return_handoffs;

CREATE OR REPLACE VIEW unified.itsp_return_handoffs AS
SELECT r.receipt_id,r.project_id,s.*
FROM unified.return_handoffs r JOIN unified.shop_return_handoffs s USING (handoff_id);

CREATE OR REPLACE VIEW unified.return_capacity AS
SELECT l.rkd_line_id AS receipt_id, l.project_id, l.version AS receipt_version,
       l.part_id, p.pn_std AS pn, l.test_result AS condition,
       greatest(0, l.qty - coalesce(d.legacy_qty,0) - coalesce(d.order_qty,0)
                     - coalesce(t.amount,0))::bigint AS available_qty
FROM public.maintenance_rkd_return_line l
JOIN public.dim_part p ON p.id=l.part_id AND p.status='active' AND p.pn_std=l.pn
JOIN public.maintenance_project j ON j.project_id=l.project_id AND j.is_active
LEFT JOIN public.v_repair_only_deductions d ON d.receipt_id=l.rkd_line_id
LEFT JOIN (
    SELECT receipt_id,sum(held_qty) AS amount FROM unified.return_handoffs GROUP BY receipt_id
) t ON t.receipt_id=l.rkd_line_id
WHERE l.line_status='active' AND l.return_type='replaced'
  AND l.receipt_kind='part' AND NOT l.review_required
  AND l.qty BETWEEN 1 AND 2147483647 AND l.qty=trunc(l.qty)
  AND (l.source='manual' OR (l.source='rkd_import' AND EXISTS (
      SELECT FROM public.maintenance_doc_import_batch b
      JOIN public.maintenance_doc_head_row h ON h.batch_id=b.batch_id
      WHERE b.batch_id=l.batch_id AND b.status='applied' AND b.doc_type='rkd_inbound'
        AND h.row_id=l.head_row_id AND h.data_status='已生效'
  )));

-- Only defective returns are in the old repair pool. Other conditions must
-- never reduce that pool below zero or qualify an item for a repair.
CREATE OR REPLACE VIEW unified.repair_handoff_deductions AS
SELECT receipt_id, sum(held_qty)::bigint AS handoff_qty
FROM unified.return_handoffs
WHERE held_qty>0 AND condition IN ('坏品','坏件','故障')
GROUP BY receipt_id;
GRANT USAGE ON SCHEMA unified TO itsp_owner;
GRANT SELECT ON unified.repair_handoff_deductions TO itsp_owner;

-- A reimport cannot replace an already dispatched source with another fact.
-- Notes and other non-identifying edits continue to use the receipt's own version.
CREATE OR REPLACE FUNCTION unified.guard_return_source()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $guard$
BEGIN
    IF ROW(NEW.rkd_line_id,NEW.project_id,NEW.part_id,NEW.pn,NEW.test_result,NEW.qty,
           NEW.return_type,NEW.line_status,NEW.receipt_kind,NEW.review_required,NEW.source,
           NEW.source_ref,NEW.head_no,NEW.batch_id,NEW.head_row_id,NEW.serial_numbers)
       IS DISTINCT FROM
       ROW(OLD.rkd_line_id,OLD.project_id,OLD.part_id,OLD.pn,OLD.test_result,OLD.qty,
           OLD.return_type,OLD.line_status,OLD.receipt_kind,OLD.review_required,OLD.source,
           OLD.source_ref,OLD.head_no,OLD.batch_id,OLD.head_row_id,OLD.serial_numbers)
       AND EXISTS (SELECT FROM unified.return_handoffs h
                   WHERE h.receipt_id=OLD.rkd_line_id AND h.held_qty>0) THEN
        RAISE EXCEPTION 'return source already allocated' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END
$guard$;

-- A zero-row relation defines the return type shared by the four commands.
CREATE OR REPLACE VIEW unified.return_result AS
SELECT NULL::uuid AS event_id,false AS replayed,h.* FROM unified.shop_return_handoffs h WHERE false;

CREATE OR REPLACE FUNCTION unified.apply_return(
    op text, source_id text, target_id uuid, expected integer,
    amount bigint, operator_id text, retry_key text
) RETURNS SETOF unified.return_result
LANGUAGE plpgsql SET search_path=pg_catalog AS $apply$
DECLARE
    company text := CASE WHEN op IN ('send','withdraw') THEN 'itsp' ELSE 'shop' END;
    previous unified.return_events;
    item unified.return_handoffs;
    source unified.return_capacity;
    payload jsonb;
    snapshot jsonb;
    eid uuid;
    source_project text;
BEGIN
    IF op IS NULL OR op NOT IN ('send','withdraw','receive','reject')
       OR expected IS NULL OR expected<1 OR operator_id IS NULL OR btrim(operator_id)=''
       OR retry_key IS NULL OR btrim(retry_key)='' OR length(retry_key)>128
       OR (op IN ('send','receive') AND (amount IS NULL OR amount<=0)) THEN
        RAISE EXCEPTION 'invalid return command';
    END IF;

    -- Source row is the same serialization point used by repair reservations.
    IF company='itsp' THEN
        SELECT l.project_id INTO source_project FROM public.maintenance_rkd_return_line l
        WHERE l.rkd_line_id=source_id FOR NO KEY UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'invalid return source'; END IF;
    END IF;
    payload := jsonb_build_array(op,source_id,source_project,target_id,expected,amount,operator_id);
    PERFORM pg_advisory_xact_lock(hashtextextended('return:'||company||':'||retry_key,0));
    SELECT * INTO previous FROM unified.return_events
    WHERE side=company AND request_key=retry_key;
    IF FOUND THEN
        IF previous.request<>payload THEN RAISE EXCEPTION 'return command key reused'; END IF;
        RETURN QUERY SELECT previous.event_id,true,h.*
            FROM jsonb_populate_record(NULL::unified.shop_return_handoffs,previous.response) h;
        RETURN;
    END IF;

    IF op='send' THEN
        SELECT c.* INTO source FROM unified.return_capacity c
        JOIN public.dim_part p ON p.id=c.part_id
        WHERE c.receipt_id=source_id AND c.receipt_version=expected
          AND p.status='active' AND p.pn_std=c.pn FOR SHARE OF p;
        IF NOT FOUND OR source.available_qty<amount THEN
            RAISE EXCEPTION 'insufficient or stale return source';
        END IF;
        INSERT INTO unified.return_handoffs(receipt_id,project_id,source_version,part_id,pn,condition,qty)
        VALUES (source_id,source.project_id,expected,source.part_id,source.pn,source.condition,amount)
        RETURNING * INTO item;
    ELSE
        SELECT * INTO item FROM unified.return_handoffs WHERE handoff_id=target_id FOR UPDATE;
        IF NOT FOUND OR item.version<>expected OR item.status NOT IN ('pending','partial') THEN
            RAISE EXCEPTION 'stale return handoff';
        END IF;
        IF op='withdraw' THEN
            IF item.receipt_id IS DISTINCT FROM source_id OR item.project_id<>source_project
               OR item.status<>'pending' THEN RAISE EXCEPTION 'cannot withdraw return'; END IF;
            item.status := 'withdrawn';
        ELSIF op='reject' THEN
            item.status := 'rejected';
        ELSE
            PERFORM 1 FROM public.dim_part p WHERE p.id=item.part_id AND p.status='active'
                AND p.pn_std=item.pn FOR SHARE;
            IF NOT FOUND OR amount>item.qty-item.received_qty THEN
                RAISE EXCEPTION 'cannot receive return';
            END IF;
            item.received_qty := item.received_qty+amount;
            item.status := CASE WHEN item.received_qty=item.qty THEN 'received' ELSE 'partial' END;
        END IF;
        UPDATE unified.return_handoffs
        SET received_qty=item.received_qty,status=item.status,version=version+1,updated_at=clock_timestamp()
        WHERE handoff_id=target_id;
    END IF;

    SELECT to_jsonb(h) INTO STRICT snapshot
    FROM unified.shop_return_handoffs h WHERE h.handoff_id=item.handoff_id;
    INSERT INTO unified.return_events(handoff_id,side,action,actor,request_key,request,response)
    VALUES (item.handoff_id,company,op,operator_id,retry_key,payload,snapshot)
    RETURNING event_id INTO eid;
    RETURN QUERY SELECT eid,false,h.* FROM jsonb_populate_record(NULL::unified.shop_return_handoffs,snapshot) h;
END
$apply$;

CREATE OR REPLACE FUNCTION unified.send_return(text,integer,bigint,text,text)
RETURNS SETOF unified.return_result LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT * FROM unified.apply_return('send',$1,NULL,$2,$3,$4,$5)
$$;
CREATE OR REPLACE FUNCTION unified.withdraw_return(text,uuid,integer,text,text)
RETURNS SETOF unified.return_result LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT * FROM unified.apply_return('withdraw',$1,$2,$3,NULL,$4,$5)
$$;
CREATE OR REPLACE FUNCTION unified.receive_return(uuid,integer,bigint,uuid,text)
RETURNS SETOF unified.return_result LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT * FROM unified.apply_return('receive',NULL,$1,$2,$3,$4::text,$5)
$$;
CREATE OR REPLACE FUNCTION unified.reject_return(uuid,integer,uuid,text)
RETURNS SETOF unified.return_result LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT * FROM unified.apply_return('reject',NULL,$1,$2,NULL,$3::text,$4)
$$;
REVOKE ALL ON FUNCTION unified.apply_return(text,text,uuid,integer,bigint,text,text),
    unified.guard_return_source(),unified.send_return(text,integer,bigint,text,text),
    unified.withdraw_return(text,uuid,integer,text,text),
    unified.receive_return(uuid,integer,bigint,uuid,text),unified.reject_return(uuid,integer,uuid,text)
    FROM PUBLIC,itsp_app,shop_app;
GRANT EXECUTE ON FUNCTION unified.send_return(text,integer,bigint,text,text),
    unified.withdraw_return(text,uuid,integer,text,text) TO itsp_app;
GRANT EXECUTE ON FUNCTION unified.receive_return(uuid,integer,bigint,uuid,text),
    unified.reject_return(uuid,integer,uuid,text) TO shop_app;
REVOKE ALL ON unified.return_handoffs,unified.return_events,unified.return_result,
    unified.repair_handoff_deductions,unified.itsp_return_handoffs,
    unified.return_capacity,unified.shop_return_handoffs FROM PUBLIC,itsp_app,shop_app;
GRANT SELECT ON unified.itsp_return_handoffs,unified.return_capacity TO itsp_app;
GRANT SELECT ON unified.shop_return_handoffs TO shop_app;
RESET ROLE;

CREATE OR REPLACE TRIGGER trg_guard_return_source BEFORE UPDATE ON public.maintenance_rkd_return_line
FOR EACH ROW EXECUTE FUNCTION unified.guard_return_source();

SET LOCAL ROLE itsp_owner;
-- Keep both legacy service contracts and deferred repair triggers intact.
CREATE OR REPLACE VIEW public.v_repair_receipt_deductions AS
SELECT receipt_id,coalesce(legacy_qty,0)::bigint AS legacy_qty,
       (coalesce(order_qty,0)+coalesce(handoff_qty,0))::bigint AS order_qty
FROM public.v_repair_only_deductions FULL JOIN unified.repair_handoff_deductions USING (receipt_id);

-- A historical voided result can acquire a deduction again without a source INSERT.
CREATE OR REPLACE FUNCTION public.guard_reactivated_repair()
RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,public AS $guard$
DECLARE
    source_id text;
BEGIN
    FOR source_id IN SELECT receipt_id FROM public.maintenance_repair_record_source
                     WHERE record_id=NEW.record_id ORDER BY receipt_id
    LOOP
        PERFORM public.assert_repair_deduction_within_receipt(source_id);
    END LOOP;
    RETURN NULL;
END
$guard$;
CREATE OR REPLACE TRIGGER trg_guard_reactivated_repair AFTER UPDATE OF status
ON public.maintenance_repair_record
FOR EACH ROW WHEN (NEW.status='active' AND OLD.status IS DISTINCT FROM NEW.status)
EXECUTE FUNCTION public.guard_reactivated_repair();
RESET ROLE;
COMMIT;
