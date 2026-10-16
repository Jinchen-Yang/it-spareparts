import { useEffect, useRef, useState } from "react";
import { ApiError, createPn, getPn, lookupPn, type Pn } from "../api";
import { recognizePhoto, type PnCandidate } from "../api/recognize";
import { registerImage, signUpload, uploadToOss, type UploadTicket } from "../api/images";
import { compressPhonePhoto } from "./compressPhonePhoto";

export type CapturePhase = "start" | "preparing" | "uploading" | "recognizing" | "review" | "saving" | "complete";

export function usePhoneCapture({ acquireUploadSlot }: { acquireUploadSlot?: (signal: AbortSignal) => Promise<() => void> } = {}) {
  const [phase, setPhase] = useState<CapturePhase>("start");
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<PnCandidate[]>([]);
  const [itemCategory, setItemCategory] = useState<string | null>(null);
  const [categoryConfidence, setCategoryConfidence] = useState<number | null>(null);
  const [selected, setSelected] = useState<Pn | null>(null);
  const [newPn, setNewPn] = useState<string | null>(null);
  const [fixed, setFixed] = useState(false);
  const [ticketReady, setTicketReady] = useState(false);
  const [hasPhoto, setHasPhoto] = useState(false);
  const [lookingUp, setLookingUp] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const alive = useRef(true);
  const controller = useRef<AbortController | null>(null);
  const photo = useRef<File | null>(null);
  const ticket = useRef<UploadTicket | null>(null);
  const fixedPn = useRef<Pn | null>(null);
  const preview = useRef<string | null>(null);

  function releasePhoto() {
    photo.current = null;
    if (preview.current) URL.revokeObjectURL(preview.current);
    preview.current = null;
  }

  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; controller.current?.abort(); releasePhoto(); ticket.current = null; fixedPn.current = null; };
  }, []);

  function active(signal: AbortSignal) { return alive.current && !signal.aborted; }
  function beginRequest() { controller.current?.abort(); const value = new AbortController(); controller.current = value; return value.signal; }
  function message(reason: unknown) { return reason instanceof Error ? reason.message : "操作未完成，请重试。"; }
  function invalidateTicket(reason: unknown) {
    if (reason instanceof ApiError && [404, 409, 410].includes(reason.status)) { ticket.current = null; setTicketReady(false); }
  }

  function reset() {
    controller.current?.abort();
    releasePhoto(); ticket.current = null; fixedPn.current = null;
    setPhase("start"); setPreviewUrl(null); setCandidates([]); setSelected(null); setNewPn(null);
    setItemCategory(null); setCategoryConfidence(null);
    setFixed(false); setTicketReady(false); setHasPhoto(false); setLookingUp(false); setError(null); setNotice(null);
  }

  async function recognize(signal: AbortSignal) {
    const currentTicket = ticket.current;
    if (!currentTicket) return;
    setPhase("recognizing");
    try {
      const response = await recognizePhoto(currentTicket.upload_id, signal);
      if (!active(signal)) return;
      setCandidates(response.candidates);
      setItemCategory(response.item_category ?? null); setCategoryConfidence(response.category_confidence ?? null);
      setNotice(response.candidates.length ? "请选择正确的 PN；已有资料排在前面。" : "没有识别到 PN，可以手动输入照片上的编号。");
    } catch (reason) {
      if (!active(signal)) return;
      invalidateTicket(reason);
      setError(message(reason));
    }
    if (active(signal)) setPhase("review");
  }

  async function save(pn: Pn, signal: AbortSignal) {
    const currentTicket = ticket.current;
    if (!currentTicket) return;
    fixedPn.current = pn;
    setSelected(pn); setNewPn(null); setFixed(true); setPhase("saving"); setError(null); setNotice(null);
    try {
      const result = await registerImage({ upload_id: currentTicket.upload_id, pn_id: pn.id, source: "phone" }, signal);
      if (!active(signal)) return;
      ticket.current = null; setTicketReady(false);
      releasePhoto(); setPreviewUrl(null); setHasPhoto(false);
      setNotice(result.restored ? "贴码照片已恢复到这个 PN。" : result.duplicate ? "这个 PN 已有同一张贴码照片，未重复添加。" : "贴码照片已加入这个 PN 的图集。" );
      setPhase("complete");
    } catch (reason) {
      if (!active(signal)) return;
      if (reason instanceof ApiError && [400, 413, 422].includes(reason.status)) {
        ticket.current = null; setTicketReady(false);
        releasePhoto(); setPreviewUrl(null); setHasPhoto(false);
        setError(`${message(reason)} 请重新拍摄或选择照片后建档。`);
      } else {
        invalidateTicket(reason);
        setError(message(reason));
      }
      setPhase("review");
    }
  }

  async function upload(signal: AbortSignal) {
    const file = photo.current;
    if (!file) return;
    setPhase("uploading"); setError(null); setNotice(null);
    ticket.current = null; setTicketReady(false);
    let releaseSlot: (() => void) | undefined;
    try {
      releaseSlot = await acquireUploadSlot?.(signal);
      if (!active(signal)) return;
      const nextTicket = await signUpload({ filename: file.name, bytes: file.size, content_type: file.type }, signal);
      if (!active(signal)) return;
      await uploadToOss(file, nextTicket, signal);
      releaseSlot?.(); releaseSlot = undefined;
      if (!active(signal)) return;
      ticket.current = nextTicket; setTicketReady(true);
      if (fixedPn.current) await save(fixedPn.current, signal);
      else await recognize(signal);
    } catch (reason) {
      if (!active(signal)) return;
      setError(message(reason)); setPhase("review");
    } finally { releaseSlot?.(); }
  }

  async function choosePhoto(file: File) {
    reset();
    const signal = beginRequest();
    setPhase("preparing");
    try {
      const prepared = await compressPhonePhoto(file, signal);
      if (!active(signal)) return;
      photo.current = prepared; setHasPhoto(true);
      preview.current = URL.createObjectURL(prepared); setPreviewUrl(preview.current);
      await upload(signal);
    } catch (reason) {
      if (!active(signal)) return;
      setError(message(reason)); setPhase("start");
    }
  }

  async function retryRecognition() {
    if (!ticket.current || fixedPn.current) return;
    clearSelection(); setCandidates([]);
    setItemCategory(null); setCategoryConfidence(null);
    await recognize(beginRequest());
  }

  function skipRecognition() {
    if (phase !== "recognizing") return;
    controller.current?.abort();
    setPhase("review"); setNotice("已跳过识别，请手动输入照片上的完整 PN。");
  }

  function clearSelection() {
    if (fixedPn.current) return;
    controller.current?.abort();
    setLookingUp(false); setSelected(null); setNewPn(null); setError(null); setNotice(null);
  }

  async function chooseCandidate(candidate: PnCandidate) {
    if (fixedPn.current) return;
    const signal = beginRequest();
    setLookingUp(true); setSelected(null); setNewPn(null); setError(null); setNotice(null);
    try {
      const pn = candidate.pn ? await getPn(candidate.pn.id, signal) : await lookupPn(candidate.raw_pn, signal);
      if (active(signal)) setSelected(pn);
    } catch (reason) {
      if (!active(signal)) return;
      if (!candidate.pn && reason instanceof ApiError && reason.status === 404) setNewPn(candidate.raw_pn);
      else setError(message(reason));
    } finally { if (active(signal)) setLookingUp(false); }
  }

  async function lookup(raw: string) {
    const value = raw.trim();
    if (!value || fixedPn.current) return;
    await chooseCandidate({ raw_pn: value, pn_norm: "", confidence: 0, pn: null });
  }

  async function confirm() {
    if (!ticket.current) return;
    const signal = beginRequest();
    if (fixedPn.current || selected) { await save(fixedPn.current || selected!, signal); return; }
    if (!newPn) return;
    setPhase("saving"); setError(null);
    try {
      const pn = await createPn(newPn, signal);
      if (active(signal)) await save(pn, signal);
    } catch (reason) {
      if (!active(signal)) return;
      if (reason instanceof ApiError && reason.status === 409) {
        try {
          const pn = await lookupPn(newPn, signal);
          if (!active(signal)) return;
          setSelected(pn); setNewPn(null);
          setNotice("这个 PN 刚刚已有记录，请核对资料后确认使用。");
        } catch (lookupError) { if (active(signal)) setError(message(lookupError)); }
      } else setError(message(reason));
      if (active(signal)) setPhase("review");
    }
  }

  return { phase, previewUrl, candidates, itemCategory, categoryConfidence, selected, newPn, fixed, ticketReady, hasPhoto, lookingUp, error, notice,
    reset, choosePhoto, retryRecognition, skipRecognition, clearSelection, chooseCandidate, lookup, confirm,
    retryUpload: () => upload(beginRequest()),
    busy: lookingUp || ["preparing", "uploading", "recognizing", "saving"].includes(phase),
  };
}
