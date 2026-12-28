import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { Alert, Button, Card, Checkbox, Empty, Modal, Popconfirm, Radio, Space, Tag, Typography } from "antd";
import { ArrowDownOutlined, ArrowUpOutlined, DeleteOutlined, HolderOutlined, ReloadOutlined } from "@ant-design/icons";
import { closestCenter, DndContext, KeyboardSensor, MouseSensor, TouchSensor, useSensor, useSensors, type DragEndEvent } from "@dnd-kit/core";
import { rectSortingStrategy, SortableContext, sortableKeyboardCoordinates, useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ApiError, getPn, type Grade, type Pn } from "../api";
import { deleteImage, updateImage, type ImageRegistration, type ImageUpdate, type PnImage } from "../api/images";
import ImageThumbnail from "./ImageThumbnail";
import ImageUploader from "./ImageUploader";
import { shopUrl } from "../deployment";

interface ImageCardProps {
  image: PnImage;
  position: number;
  isMain: boolean;
  disabled: boolean;
  previous?: PnImage;
  next?: PnImage;
  preview: (image: PnImage) => void;
  change: (image: PnImage, patch: Omit<ImageUpdate, "expected_revision">) => void;
  remove: (image: PnImage) => Promise<void>;
}

function GalleryImageCard({ image, position, isMain, disabled, previous, next, preview, change, remove }: ImageCardProps) {
  const candidate = image.status === "candidate";
  const { attributes, listeners, setNodeRef, setActivatorNodeRef, transform, transition, isDragging } = useSortable({ id: image.id, disabled: disabled || candidate });
  const style: CSSProperties = { transform: CSS.Transform.toString(transform), transition, opacity: isDragging ? 0.65 : 1 };

  return <li ref={setNodeRef} style={style} className="gallery-image-card">
    <div className="gallery-image-heading"><span>图片 {position + 1}</span><Space size={4} wrap>{isMain && <Tag color="blue">通用主图</Tag>}{image.is_defect && <Tag color="orange">瑕疵图</Tag>}{image.has_foreign_watermark && <Tag color="orange">含他人水印</Tag>}</Space></div>
    <button type="button" className="image-preview-button" onClick={() => preview(image)} aria-label={`查看图片 ${position + 1} 原图`}><ImageThumbnail image={image} alt={`PN 图片 ${position + 1}`} /></button>
    <div className="gallery-image-actions">
      {!candidate && <Space size={4}>
        <Button ref={setActivatorNodeRef} size="small" className="drag-handle" {...attributes} {...listeners} disabled={disabled} aria-label={`拖动图片 ${position + 1} 排序`} title="拖动排序；键盘按空格后用方向键移动" icon={<HolderOutlined aria-hidden="true" />} />
        <Button size="small" disabled={disabled || !previous} aria-label={`上移图片 ${position + 1}`} icon={<ArrowUpOutlined aria-hidden="true" />} onClick={() => previous && change(image, { sort_order: previous.sort_order })} />
        <Button size="small" disabled={disabled || !next} aria-label={`下移图片 ${position + 1}`} icon={<ArrowDownOutlined aria-hidden="true" />} onClick={() => next && change(image, { sort_order: next.sort_order })} />
      </Space>}
      <Space size={4} wrap>
        {candidate ? <Button size="small" disabled={disabled} onClick={() => change(image, { status: "gallery" })}>移入图集</Button> : !image.is_defect && <Button size="small" disabled={disabled || isMain} onClick={() => change(image, { sort_order: 0 })}>设为通用主图</Button>}
        <Button size="small" disabled={disabled} onClick={() => change(image, { is_defect: !image.is_defect })}>{image.is_defect ? "取消瑕疵标记" : "标为瑕疵图"}</Button>
        <Popconfirm title="删除这张图片？" description="删除后不再展示，原文件保留。" okText="删除" cancelText="取消" onConfirm={() => remove(image)} disabled={disabled}>
          <Button size="small" danger disabled={disabled} aria-label={`删除图片 ${position + 1}`} icon={<DeleteOutlined aria-hidden="true" />}>删除</Button>
        </Popconfirm>
      </Space>
    </div>
  </li>;
}

export default function PnGallery({ pn, onPnChange, grade: selectedGrade, onGradeChange, hideGradeControl = false }: { pn: Pn; onPnChange: (value: Pn) => void; grade?: Grade; onGradeChange?: (value: Grade) => void; hideGradeControl?: boolean }) {
  const [localGrade, setLocalGrade] = useState<Grade>("good");
  const grade = selectedGrade ?? localGrade;
  const [uploadDefect, setUploadDefect] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [preview, setPreview] = useState<PnImage | null>(null);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [pollAttempt, setPollAttempt] = useState(0);
  const mounted = useRef(true);
  const readController = useRef<AbortController | null>(null);
  const writeController = useRef<AbortController | null>(null);
  const images = [...(pn.images || [])].sort((left, right) => left.sort_order - right.sort_order);
  const candidates = pn.candidates || [];
  const visibleImages = images.filter((image) => grade === "bad" || !image.is_defect);
  const visibleCandidates = candidates.filter((image) => grade === "bad" || !image.is_defect);
  const pending = [...images, ...candidates].some((image) => image.thumbnail_status === "pending");
  const failed = [...images, ...candidates].some((image) => image.thumbnail_status === "failed");
  const busy = uploading || mutating;
  const sensors = useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 8 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 200, tolerance: 5 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  useEffect(() => { setPreview(null); }, [grade]);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; readController.current?.abort(); writeController.current?.abort(); };
  }, []);

  const refresh = useCallback(async (manual = false) => {
    readController.current?.abort();
    const controller = new AbortController();
    readController.current = controller;
    if (manual) { setRefreshing(true); setError(null); }
    try {
      const result = await getPn(pn.id, controller.signal);
      if (!controller.signal.aborted && mounted.current) onPnChange(result);
      return !controller.signal.aborted;
    } catch (reason) {
      if (!controller.signal.aborted && mounted.current) setError(reason instanceof Error ? reason.message : "图集刷新失败，请重试。");
      return false;
    } finally {
      if (manual && mounted.current) setRefreshing(false);
    }
  }, [pn.id, onPnChange]);

  useEffect(() => {
    if (!pending || busy) return;
    let attempts = 0;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      clearTimeout(timer);
      if (!stopped && !document.hidden && attempts < 12) timer = setTimeout(async () => {
        attempts += 1;
        const ok = await refresh();
        if (ok) schedule();
      }, 5_000);
    };
    schedule();
    document.addEventListener("visibilitychange", schedule);
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener("visibilitychange", schedule); };
  }, [pending, busy, pn.id, pollAttempt, refresh]);

  async function perform(operation: (signal: AbortSignal) => Promise<unknown>) {
    if (busy) return;
    const controller = new AbortController();
    writeController.current = controller;
    setMutating(true);
    setError(null);
    setNotice(null);
    try {
      await operation(controller.signal);
      if (!controller.signal.aborted) await refresh();
    } catch (reason) {
      if (controller.signal.aborted || !mounted.current) return;
      if (reason instanceof ApiError && reason.status === 409) {
        const refreshed = await refresh();
        if (mounted.current) setNotice(refreshed ? "图集已被其他人修改，已刷新，请重新操作。" : "图集已被其他人修改，请刷新后重新操作。");
      } else {
        setError(reason instanceof Error ? reason.message : "图片操作失败，请重试。");
      }
    } finally {
      if (mounted.current) setMutating(false);
    }
  }

  function change(image: PnImage, patch: Omit<ImageUpdate, "expected_revision">) {
    void perform((signal) => updateImage(image.id, { expected_revision: pn.gallery_revision, ...patch }, signal));
  }

  async function remove(image: PnImage) {
    await perform((signal) => deleteImage(image.id, pn.gallery_revision, signal));
  }

  function registered(result: ImageRegistration) {
    setNotice(result.restored ? "已恢复此前删除的图片。" : result.duplicate ? "该图片已在此 PN 中，未重复添加。" : null);
    void refresh();
  }

  function dragEnd({ active, over }: DragEndEvent) {
    if (!over || active.id === over.id) return;
    const source = images.find((image) => image.id === active.id);
    const target = images.find((image) => image.id === over.id);
    if (source && target) change(source, { sort_order: target.sort_order });
  }

  const card = (image: PnImage, index: number, candidate = false) => <GalleryImageCard key={image.id} image={image} position={index} isMain={!candidate && pn.main_image?.id === image.id} disabled={busy} previous={candidate ? undefined : visibleImages[index - 1]} next={candidate ? undefined : visibleImages[index + 1]} preview={(value) => { setPreviewFailed(false); setPreview(value); }} change={change} remove={remove} />;

  return <Card title="PN 图集" className="pn-gallery" extra={<Button size="small" icon={<ReloadOutlined aria-hidden="true" />} loading={refreshing} disabled={busy} onClick={() => { setPollAttempt((value) => value + 1); void refresh(true); }}>刷新图集</Button>}>
    <Typography.Paragraph type="secondary">通用图片按 PN 共用，瑕疵图仅在坏件视图显示。拖动手柄排序，也可以使用上移、下移按钮。</Typography.Paragraph>
    {!hideGradeControl && <Radio.Group aria-label="图片视图" className="gallery-grade" value={grade} onChange={(event) => { setLocalGrade(event.target.value); onGradeChange?.(event.target.value); setPreview(null); }}><Radio.Button value="good">好件图片</Radio.Button><Radio.Button value="bad">坏件图片</Radio.Button></Radio.Group>}
    {error && <Alert type="error" showIcon message={error} className="form-alert" />}
    {notice && <Alert type="warning" showIcon message={notice} className="form-alert" closable onClose={() => setNotice(null)} />}
    {pending && <Alert type="info" showIcon message="部分缩略图正在处理，会短时自动刷新；也可手动刷新查看结果。" className="form-alert" />}
    {failed && <Alert type="warning" showIcon message="部分缩略图生成失败，原图仍保留。可点图片查看原图，处理恢复后刷新。" className="form-alert" />}
    <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={dragEnd} accessibility={{ screenReaderInstructions: { draggable: "按空格拿起图片，使用方向键移动，再按空格放下，按 Escape 取消。也可使用图片上的上移、下移按钮。" } }}>
      <SortableContext items={visibleImages.map((image) => image.id)} strategy={rectSortingStrategy}>
        {visibleImages.length ? <ul className="gallery-grid" aria-label="PN 图集图片">{visibleImages.map((image, index) => card(image, index))}</ul> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={grade === "good" ? "暂无通用图片" : "暂无图库图片"} />}
      </SortableContext>
    </DndContext>
    <div className="gallery-upload">
      {grade === "bad" && <Checkbox className="defect-upload-choice" checked={uploadDefect} disabled={uploading} onChange={(event) => setUploadDefect(event.target.checked)}>本次上传为坏件瑕疵图</Checkbox>}
      <ImageUploader key={pn.id} pnId={pn.id} pn={pn} isDefect={grade === "bad" && uploadDefect} disabled={mutating} onRegistered={registered} onBusyChange={setUploading} />
    </div>
    <div className="candidate-section"><Typography.Title level={3} className="section-title">候选图（{visibleCandidates.length}）</Typography.Title><Typography.Paragraph type="secondary">选中的候选图会追加到图集。</Typography.Paragraph>{visibleCandidates.length ? <ul className="gallery-grid" aria-label="候选图片">{visibleCandidates.map((image, index) => card(image, index, true))}</ul> : <Typography.Text type="secondary">暂无候选图</Typography.Text>}</div>
    <Modal title="查看原图" open={!!preview} footer={null} width={900} destroyOnHidden onCancel={() => setPreview(null)}>
      {preview && (previewFailed ? <Alert type="warning" message="原图暂时无法加载，请关闭后刷新图集重试。" /> : <img className="original-image" src={shopUrl(preview.url)} alt={preview.is_defect ? "坏件瑕疵原图" : "PN 通用原图"} crossOrigin="anonymous" referrerPolicy="no-referrer" onError={() => setPreviewFailed(true)} />)}
    </Modal>
  </Card>;
}
