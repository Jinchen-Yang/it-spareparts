import PageSkeleton from "../components/PageSkeleton";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Card, Tag, Empty, Space, Button, Select, InputNumber, Alert } from "antd";
import type { ColumnsType } from "antd/es/table";
import ResizableTable from "../components/ResizableTable";
import PageHeader from "../components/PageHeader";
import { latestActiveOffer, LatestPriceTag } from "./presales/shared";
import LivePartSearch from "../components/parts/LivePartSearch";
import PartThumb from "../components/gallery/PartThumb";
import { presales, type Offer } from "../api/presales";
import { readPermissionMap } from "../nav";
import type { PartSuggestion, UnifiedSearchItem } from "../api/search";
import { usePartSearch } from "./partSearch/usePartSearch";
import { PartOverviewSection } from "./partSearch/PartOverviewSection";
import "./PartSearchPage.css";
import "./presales/presales.css";

// 按登录用户权限决定是否展示成本/利润卡片（后端已把值脱敏成 null，前端再把空卡片整张藏掉）
const canSee = (key: string) => {
  if ((localStorage.getItem("role") || "") === "admin") return true;
  try { return JSON.parse(localStorage.getItem("permissions") || "{}")[key] === true; }
  catch { return false; }
};

/**
 * 型号查询：URL 驱动（与采购三页同范式）——
 *   /parts?q=<查询>            搜索
 *   /parts?part_id=<ID>        稳定深链：直开该型号全景（刷新/前进/后退/分享均保持）
 *   /parts?pn=<PN>             兼容入口：按 PN 解析后自动改写成 part_id 深链
 * 精确命中（exact）唯一主结果自动打开全景，相似候选降级到"相似型号"独立区域。
 */
export default function PartSearchPage() {
  const [denied, setDenied] = useState(false);
  return denied
    ? <Alert type="warning" showIcon message="型号访问权限已变化，请重新登录后查看。" />
    : <PartSearchResults onDenied={() => setDenied(true)} />;
}

function PartSearchResults({ onDenied }: { onDenied: () => void }) {
  const {
    returnToPool, urlPartId, urlPn, ov, loadingOv, loadOverview, session, substituteControls,
    currentResults, searching, error, retry, similarError, retrySimilar, retrySearch,
    openPart, openByPn, selectSuggestion, onSearch,
    qInput, setQInput, queryError, setQueryError,
    cats, minorOpts, catMajor, setCatMajor, catMinor, setCatMinor,
    partType, setPartType, iface, setIface, capMin, setCapMin, capMax, setCapMax,
  } = usePartSearch(onDenied);

  // 权限快照绑定当前登录周期；App 在 token 变化时重挂 Router/页面。
  // 组件存活期间不重读可变 localStorage，避免 DevTools 改值后借无关重渲染点亮入口。
  const [{ canEditSubstitutes, canEditPartDetails, canSeePresales }] = useState(() => {
    const role = localStorage.getItem("role") || "";
    return {
      canEditSubstitutes: ["admin", "purchaser"].includes(role),
      // 详情页轻量编辑与「备件主数据」共用权限；后端 /parts/master 仍做最终准入。
      canEditPartDetails: canSee("page_master_data"),
      canSeePresales: role === "admin" || readPermissionMap().page_presales === true,
    };
  });

  const [suggestions, setSuggestions] = useState<PartSuggestion[]>([]);
  const [latest, setLatest] = useState<{ key: string; offers: Record<number, Offer | undefined> }>({ key: "", offers: {} });
  const canCost = canSee("data_purchase_cost");   // 销售看不到 → 隐藏成本卡片
  const canProfit = canSee("data_profit");
  // 与全景加载保持相同优先级。新型号尚未返回时也要立即撤下旧型号的写入口。
  const currentOverview = ov && (urlPartId ? ov.part.id === Number(urlPartId) : ov.part.pn_std === urlPn)
    ? ov : null;
  // 联想、结果与当前全景共用一次批量报价请求；同组 ID 的顺序/重复项不触发重查。
  const pricePartIds = [...new Set([
    ...suggestions.map((item) => item.part_id),
    ...(currentResults?.items || []).map((item) => item.part_id),
    ...(currentResults?.similar_items || []).map((item) => item.part_id),
    ...(currentOverview ? [currentOverview.part.id] : []),
  ])].filter((id) => id > 0).sort((a, b) => a - b).join(",");
  useEffect(() => {
    setLatest({ key: "", offers: {} });
    if (!canSeePresales || !pricePartIds || searching) return;
    let cancelled = false;
    const ids = pricePartIds.split(",").map(Number);
    presales.library(ids).then((groups) => {
      if (cancelled) return;
      setLatest({ key: pricePartIds, offers: Object.fromEntries(ids.map((id) => [id, latestActiveOffer(groups[id] || [])])) });
    }).catch(() => { /* 报价加载失败不影响型号查询。 */ });
    return () => { cancelled = true; };
  }, [canSeePresales, pricePartIds, searching]);
  const priceTag = (partId: number) => canSeePresales && !searching
    ? <LatestPriceTag offer={latest.key === pricePartIds ? latest.offers[partId] : undefined} /> : null;

  const hitCols: ColumnsType<UnifiedSearchItem> = [
    {
      title: "型号 (PN)", dataIndex: "pn_std", width: 220,
      render: (v, r) => (
        <Space size={4} wrap>
          <Button type="link" size="small" onClick={() => openPart(r)}>
            {v} {r.needs_review && <Tag color="orange">待复核</Tag>}
            {r.is_excluded && <Tag color="red">已排除</Tag>}
          </Button>
          {priceTag(r.part_id)}
        </Space>
      ),
    },
    {
      title: "匹配度", dataIndex: "score", width: 150,
      render: (v: number | undefined, r) =>
        v == null ? "-" : (
          <span title={`${r.match_reason || ""}${r.matched_text ? `｜命中：${r.matched_text}` : ""}`}>
            <Tag color={r.match_type === "exact_pn" || r.match_type === "exact_alias"
              ? "green" : v >= 0.6 ? "cyan" : v >= 0.35 ? "blue" : "default"}>
              {r.match_type === "exact_pn" ? "精确"
                : r.match_type === "exact_alias" ? "别名精确"
                : `${(v * 100).toFixed(0)}%`}
            </Tag>
            <span style={{ color: "#999", fontSize: 12 }}>
              {(r.match_reason || "").split("；")[0]}
            </span>
          </span>
        ),
    },
    { title: "描述", dataIndex: "description", ellipsis: true },
    { title: "品牌", dataIndex: "brand", width: 140 },
    { title: "品类", dataIndex: "category_major", width: 140 },
    { title: "互通池", dataIndex: "pool_name", width: 150, ellipsis: true,
      render: (v: string | null, r) => v
        ? <Tag color="geekblue" title={`池 ID ${r.pool_group_id}`}>{v}</Tag>
        : <span style={{ color: "#bbb" }}>-</span> },
    { title: "规格", key: "specs", width: 240,
      render: (_, r: any) => {
        const s = r.specs || {};
        const order = ["part_type", "capacity", "interface", "rpm", "generation", "frequency", "form_factor"];
        const tags = order.filter((k) => s[k]).map((k) => <Tag key={k}>{s[k]}</Tag>);
        return tags.length ? tags : <span style={{ color: "#bbb" }}>-</span>;
      } },
  ];

  const exactItem = currentResults?.exact ? currentResults.items[0] : undefined;
  const similar = currentResults?.similar_items || [];

  return (
    <div className="part-search-page">
      <PageHeader
        title="型号查询"
        subtitle="按型号 / 品牌 / 描述近似搜索，点击型号查看完整全景（采购 · 销售 · 库存 · 成本 · 毛利）"
        extra={returnToPool ? <Link to={returnToPool}>返回互通池分析</Link> : undefined}
      />
      <Card className="part-search-form-card">
        <form aria-label="型号查询条件" onSubmit={(event) => { event.preventDefault(); onSearch(); }}
          onKeyDown={(event) => {
            if (event.key === "Enter" && (event.nativeEvent.isComposing || event.keyCode === 229)) event.preventDefault();
          }}>
          <div className="part-search-keyword">
            <LivePartSearch
              inputValue={qInput}
              renderThumb={(item) => <span className="live-part-search-thumb" aria-hidden>
                <PartThumb partId={item.part_id} pn={item.pn_std} size={40} />
              </span>}
              renderBadges={(item) => priceTag(item.part_id)}
              onSuggestionsChange={setSuggestions}
              onInputChange={(text) => { setQInput(text); setQueryError(false); }}
              inputProps={{
                "aria-label": "型号或关键词",
                "aria-invalid": queryError || undefined,
                "aria-describedby": queryError ? "part-query-error" : undefined,
                status: queryError ? "error" : undefined,
                placeholder: "输入型号 (PN) 或描述关键词；规格条件可单独使用",
                size: "large",
              }}
              onChange={(items) => {
                const item = items[0];
                if (!item) return;
                selectSuggestion(item);
              }}
            />
            <Button type="primary" htmlType="submit" size="large" loading={searching}>搜索</Button>
          </div>
          {queryError && <div id="part-query-error" role="alert" className="part-query-error">请输入型号或关键词</div>}
          <div className="part-search-filters">
            <Select aria-label="一级品类" allowClear showSearch placeholder="一级品类（全品类）" value={catMajor}
              onChange={(v) => { setCatMajor(v); setCatMinor(undefined); }}
              options={cats.map((c) => ({ value: c.major }))} />
            <Select aria-label="二级品类" allowClear showSearch placeholder="二级品类" value={catMinor} onChange={setCatMinor}
              disabled={!catMajor} options={minorOpts.map((m) => ({ value: m }))} />
            <Select aria-label="部件类型" allowClear placeholder="部件类型" value={partType} onChange={setPartType}
              options={[{ value: "HDD" }, { value: "SSD" }, { value: "RAM", label: "内存" }]} />
            <Select aria-label="接口" allowClear placeholder="接口" value={iface} onChange={setIface}
              options={["SAS", "SATA", "NVME", "FC", "SCSI"].map((v) => ({ value: v }))} />
            <InputNumber aria-label="最小容量" placeholder="容量≥" suffix="GB" value={capMin} onChange={setCapMin} min={0} />
            <InputNumber aria-label="最大容量" placeholder="容量≤" suffix="GB" value={capMax} onChange={setCapMax} min={0} />
          </div>
        </form>
      </Card>

      {currentResults?.ambiguous && (
        <Alert
          type="warning" showIcon message="该写法命中多个型号（歧义）"
          description="同一写法对应多个未合并型号或多个别名指向不同目标，请人工从下表选择正确型号；如属重复数据，请在主数据管理中合并治理。"
        />
      )}

      {similarError === "changed" && (
        <Button size="small" onClick={retrySearch}>
          型号匹配已变化，重新搜索
        </Button>
      )}
      {exactItem ? (
        <div className="part-match-results">
          <Card title="精确匹配" size="small">
            <Button type="link" size="small" onClick={() => openPart(exactItem)} style={{ fontFamily: "monospace", fontWeight: 600 }}>
              {exactItem.pn_std}
            </Button>
            {priceTag(exactItem.part_id)}
            <Tag color="green">{exactItem.match_type === "exact_alias"
              ? `别名精确：${exactItem.matched_text}` : "PN 精确匹配"}</Tag>
            {exactItem.pool_name && <Tag color="geekblue">互通池：{exactItem.pool_name}</Tag>}
            <div className="part-match-description">{exactItem.description || ""}</div>
          </Card>
          {currentResults?.similar_deferred && (
            similarError === "network"
              ? <Button size="small" onClick={retrySimilar}>重试加载相似型号</Button>
              : <span role="status">正在加载相似型号…</span>
          )}
          {similar.length > 0 && <Card title="相似型号" size="small">
            <div className="part-similar-list" aria-label="相似型号候选">
              {similar.map((it) => <div key={it.part_id}>
                <Button type="link" size="small" onClick={() => openPart(it)} title={it.description || undefined}>
                  {it.pn_std}
                </Button>
                {priceTag(it.part_id)}
                <small>{it.match_reason || "非精确命中，仅供参考"}</small>
                {it.needs_review && <Tag color="orange">待复核</Tag>}
                {it.is_excluded && <Tag color="red">已排除</Tag>}
              </div>)}
            </div>
          </Card>}
        </div>
      ) : (currentResults && currentResults.items.length > 0 && (
        <Card title="搜索结果" size="small">
          <ResizableTable storageKey="search-hits" rowKey="pn_std" size="small" columns={hitCols}
            dataSource={currentResults.items} pagination={{ pageSize: 10 }} scroll={{ x: 900 }} />
        </Card>
      ))}

      <PartOverviewSection
        key={currentOverview?.part.id} session={session} substituteControls={substituteControls}
        ov={currentOverview} loadingOv={loadingOv} loadOverview={loadOverview} openByPn={openByPn}
        urlPartId={urlPartId} urlPn={urlPn} priceTag={priceTag}
        canEditSubstitutes={canEditSubstitutes} canEditPartDetails={canEditPartDetails}
        canSeePresales={canSeePresales} canCost={canCost} canProfit={canProfit}
      />
      {!currentOverview && (error ? (
        <Alert
          type="error" showIcon message="加载失败" description={error}
          action={
            <Button size="small" onClick={retry}>
              重试
            </Button>
          }
        />
      ) : (
        searching || loadingOv ? <PageSkeleton label="加载中…" /> : <Empty description="搜索并点击型号查看全景" />
      ))}
    </div>
  );
}
