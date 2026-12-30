import PageHeader from "../../components/PageHeader";
import { COLORS, TAG_STYLES } from "../../theme";
import { lazy, Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  Alert,
  Badge,
  Button,
  Card,
  Col,
  DatePicker,
  Empty,
  Input,
  Row,
  Segmented,
  Select,
  Space,
  Spin,
  Tag,
  Typography,
} from "antd";
import { DownOutlined, FilterOutlined, UpOutlined } from "@ant-design/icons";
import type { Dayjs } from "dayjs";
import type { CardStatus } from "../../api/maintenanceBossBoard";
import type { RangePreset } from "../../api/maintenanceWorkbooks";
import {
  RANGE_LABELS,
  applySparePartLines,
  downloadSparePartLines,
  validateSparePartLines,
} from "../../api/maintenanceWorkbooks";
import MaintenanceMovementSearch from "../../components/maintenance/MaintenanceMovementSearch";
import MaintenanceProjectDirectoryButton from "../../components/maintenance/MaintenanceProjectDirectoryButton";
import ProjectCard from "../../components/maintenance/ProjectCard";
import MaintenanceBatchTransferButton from "../../components/maintenance/MaintenanceBatchTransferButton";
import MaintenanceProjectExportButton from "../../components/maintenance/MaintenanceProjectExportButton";
import {
  BOARD_BUSINESS_TYPE_CODES,
  BOARD_BUSINESS_TYPE_LABELS,
  boardBusinessTypeParam,
  type BoardBusinessTypeCode,
} from "../../api/maintenanceBossBoard";
import WorkbookRoundTrip from "../../components/maintenance/WorkbookRoundTrip";
import { readPermissionMap } from "../../nav";
import { readMaintenanceCapabilities } from "../../components/maintenance/maintenancePermissions";
import { forgetWallPosition, useProjectWall, type LifecycleFilter, type ProjectSort } from "./useProjectWall";

const GlobalMaintenanceRowWorkbench = lazy(() => import("../../components/maintenance/GlobalMaintenanceRowWorkbench"));

const { Text } = Typography;
const { RangePicker } = DatePicker;

const FILTERS_EXPANDED_KEY = "maintenance.home.filters-expanded";
const STATUS_LABELS: Record<CardStatus, string> = { normal: "正常", warning: "提醒", alert: "报警" };

// ===== 筛选 URL 化（v1.35 #N3）：期限/业务类型/状态/排序/关键词全入 query，
// 浏览器后退与项目面板「返回项目墙」都能回到筛选后的墙。分页/滚动位置不入 URL。 =====

/** URL lifecycle → 有效值；非法/缺省回退「进行中」（all 是后端原生值，直开 URL 可带入）。 */
function readLifecycle(spec: string | null, canViewContract: boolean): LifecycleFilter {
  if (spec === "ended" || spec === "missing" || spec === "all") return spec;
  // 回款已完成桶由合同财务数据推得：无权限的账号与旧 UI 一致，不让 URL 直开绕过。
  if (spec === "payment_complete" && canViewContract) return spec;
  return "ongoing";
}

/** URL CSV → 选中业务类型档；缺省/空/全是未知码 → 六档全选（空选=全选语义不变）。 */
function readBusinessTypes(spec: string | null): BoardBusinessTypeCode[] {
  if (!spec) return [...BOARD_BUSINESS_TYPE_CODES];
  const selected = spec.split(",").map((value) => value.trim()).filter(Boolean);
  const known = BOARD_BUSINESS_TYPE_CODES.filter((code) => selected.includes(code));
  return known.length ? known : [...BOARD_BUSINESS_TYPE_CODES];
}

/** URL status → 卡片三态；非法值回退不过滤。 */
function readStatus(spec: string | null): CardStatus | undefined {
  return spec === "normal" || spec === "warning" || spec === "alert" ? spec : undefined;
}

/**
 * 维保主页（项目卡墙）——页面定稿两页之一（REQUIREMENTS #33/#34/#35/#37/#38）。
 *
 * 顶部筛选（进行中默认 / 已结束、正常/提醒/报警、模糊搜索）＋ 一行 5 卡下滑无限加载
 * ＋ 全局下载全项目备件行级表（改价补价上传覆盖＝真实源）。
 *
 * 布局（issue 267）：页头行＝标题副标（左）＋全局操作（右：需求单与同步入口 /
 * 日期区间 / 全项目备件行级表）；筛选行独立一行，只放筛项目的四个控件。
 * 全局操作从筛选行解放出来，轻重分开。
 *
 * 「需关注」不再是独立栏目：超预算即黄/红，直接体现在卡片状态上（#43）。
 */
export function MaintenanceHomePage() {
  const [denied, setDenied] = useState(false);
  const revoke = useCallback(() => {
    forgetWallPosition();
    setDenied(true);
  }, []);
  // 整体卸载，连同可能已打开的导出、批量移交及上传确认框一起清除。
  if (denied) return <Alert type="warning" showIcon message="项目访问权限已变化，请重新登录后查看。" />;
  return <ProjectWall revoke={revoke} />;
}

function ProjectWall({ revoke }: { revoke: () => void }) {
  const permissions = readPermissionMap();
  const canUpload = !!permissions.action_maintenance_expense_collection_upload;
  const { canViewCost, canViewContract } = readMaintenanceCapabilities();
  // 成本率和状态都由成本、合同额共同推算。仅有成本权限时仍能按备件成本或需关注排序。
  const canViewRatio = canViewCost && canViewContract;
  // 首项为当前权限的默认值，URL、下拉框和请求共用同一组选项。
  const sortOptions: { label: string; value: ProjectSort }[] = [
    ...(canViewRatio ? [{ label: "成本率降序", value: "cost_ratio" as const }] : []),
    { label: "项目名称", value: "name" },
    ...(canViewCost ? [{ label: "备件成本", value: "known_cost" as const }] : []),
    { label: "订单数", value: "orders" },
    ...(canViewCost ? [{ label: "需关注", value: "attention" as const }] : []),
  ];
  const defaultSort = sortOptions[0].value;
  const [searchParams, setSearchParams] = useSearchParams();
  const lifecycle = readLifecycle(searchParams.get("lifecycle"), canViewContract);
  // 业务类型（2026-09-08 客户需求；2026-09-16 新增拆改配服务）：与期限状态**叠加**的独立一维。
  // 默认六档全选＝不排除任何项目：生产 648 个项目 647 个未标注，默认排除等于把
  // 卡墙筛空（R5）。用户主动取消勾选才开始收窄。
  const businessTypeSpec = searchParams.get("business_type");
  const businessTypes = useMemo(
    () => readBusinessTypes(businessTypeSpec),
    [businessTypeSpec],
  );
  const status = canViewRatio ? readStatus(searchParams.get("status")) : undefined;
  const requestedSort = searchParams.get("sort");
  const sort = sortOptions.find((option) => option.value === requestedSort)?.value ?? defaultSort;
  // 关键词是已提交的 URL 参数：输入框只存本地草稿，回车/搜索按钮才提交（与分析页同范式）。
  const keyword = searchParams.get("q") ?? "";
  const [searchInput, setSearchInput] = useState(keyword);
  useEffect(() => { setSearchInput(keyword); }, [keyword]);
  /** 筛选写穿到 URL（merge + replace）：默认值/空值删除参数，保持 URL 只携带有效筛选。 */
  const patchParams = useCallback((next: Record<string, string | null>) => {
    setSearchParams((prev) => {
      const merged = new URLSearchParams(prev);
      for (const [key, value] of Object.entries(next)) {
        if (value === null || value === "") merged.delete(key);
        else merged.set(key, value);
      }
      return merged;
    }, { replace: true });
  }, [setSearchParams]);
  const [filtersExpanded, setFiltersExpanded] = useState(() => {
    try {
      return localStorage.getItem(FILTERS_EXPANDED_KEY) !== "false";
    } catch {
      return true;
    }
  });
  // 全选和空选都不收窄，因此没有业务类型条件胶囊；期限和排序不计入条件数。
  const activeBusinessTypes = boardBusinessTypeParam(businessTypes) === "all" ? [] : businessTypes;
  const activeFilterCount = activeBusinessTypes.length + Number(!!status) + Number(!!keyword.trim());
  const toggleFilters = () => {
    const expanded = !filtersExpanded;
    setFiltersExpanded(expanded);
    try {
      localStorage.setItem(FILTERS_EXPANDED_KEY, String(expanded));
    } catch {
      // 浏览器禁用存储时仍允许折叠，只是不跨访问记忆。
    }
  };
  const { rows, loading, done, error, hiddenByBusinessType, sentinel, rememberPosition, retry, refresh } =
    useProjectWall({ lifecycle, status, keyword, sort, businessTypes, revoke });
  const [rangePreset, setRangePreset] = useState<RangePreset>("this_month");
  const [customRange, setCustomRange] = useState<[Dayjs, Dayjs] | null>(null);
  const [rowWorkbenchOpen, setRowWorkbenchOpen] = useState(false);

  const rangeParams = () => {
    if (rangePreset !== "custom") return { range: rangePreset };
    if (!customRange) throw new Error("请选择自定义日期区间");
    return {
      range: "custom" as const,
      from: customRange[0].format("YYYY-MM-DD"),
      to: customRange[1].format("YYYY-MM-DD"),
    };
  };

  return (
    <Space direction="vertical" size={16} style={{ width: "100%" }}>
      <PageHeader title="维保项目"
        subtitle="超预算的项目会变黄、变红；点卡片进项目看明细"
        extra={
          <Space size={8} align="start" wrap>
            <Link to="/maintenance/demands">
              <Button>需求单与同步</Button>
            </Link>
            <MaintenanceBatchTransferButton
              filters={{
                lifecycle,
                sort,
                business_type: boardBusinessTypeParam(businessTypes),
                ...(status ? { card_status: status } : {}),
                ...(keyword.trim() ? { q: keyword.trim() } : {}),
              }}
              onApplied={refresh}
            />
            <MaintenanceProjectExportButton
              filters={{
                lifecycle,
                sort,
                business_type: boardBusinessTypeParam(businessTypes),
                ...(status ? { card_status: status } : {}),
                ...(keyword.trim() ? { q: keyword.trim() } : {}),
              }}
            />
            <Select
              style={{ width: 110 }}
              value={rangePreset}
              onChange={(value) => setRangePreset(value as RangePreset)}
              options={(Object.keys(RANGE_LABELS) as RangePreset[]).map((key) => ({
                label: RANGE_LABELS[key],
                value: key,
              }))}
            />
            {rangePreset === "custom" ? (
              <RangePicker
                onChange={(value) =>
                  setCustomRange(value as [Dayjs, Dayjs] | null)
                }
              />
            ) : null}
            <WorkbookRoundTrip
              title="全项目备件行级表"
              filename={`spare-part-lines-${rangePreset}.xlsx`}
              canUpload={canUpload}
              hint="下载 → 改价/补价 → 上传覆盖＝真实源"
              onDownload={async () => downloadSparePartLines(rangeParams())}
              onValidate={validateSparePartLines}
              onApply={applySparePartLines}
              onAfterApply={refresh}
            />
            <Button aria-expanded={rowWorkbenchOpen} aria-controls="maintenance-global-row-workbench"
              onClick={() => setRowWorkbenchOpen((opened) => !opened)}>
              {rowWorkbenchOpen ? "收起备件行筛选" : "筛选备件行"}
            </Button>
          </Space>
        } />
      <MaintenanceMovementSearch />
      <MaintenanceProjectDirectoryButton />
      {rowWorkbenchOpen ? <div id="maintenance-global-row-workbench">
        {rangePreset === "custom" && !customRange
          ? <Alert type="info" showIcon message="请选择自定义日期区间后查询备件行。" />
          : <Suspense fallback={<Spin tip="正在加载备件行级表"><div style={{ height: 80 }} /></Spin>}>
            <GlobalMaintenanceRowWorkbench rangeParams={rangeParams()} />
          </Suspense>}
      </div> : null}


      {/* 期限常驻；折叠只改变控件可见性，不改变筛选与导出参数。 */}
      <Card size="small">
        <Row justify="space-between" align="middle" gutter={[12, 12]}>
          <Col style={{ minWidth: 0, maxWidth: "100%", overflowX: "auto" }}>
          <Segmented
            value={lifecycle}
            onChange={(value) => patchParams({ lifecycle: value === "ongoing" ? null : String(value) })}
            options={[
              { label: "进行中", value: "ongoing" },
              { label: "已结束", value: "ended" },
              { label: "期限缺失", value: "missing" },
              ...(canViewContract
                ? [{ label: "回款已完成", value: "payment_complete" as const }]
                : []),
            ]}
          />
          </Col>
          <Col>
            <Badge count={activeFilterCount} size="small" color={COLORS.accent} data-testid="active-filter-count">
              <Button
                icon={<FilterOutlined />}
                aria-label="筛选"
                aria-expanded={filtersExpanded}
                aria-controls="maintenance-home-filters"
                onClick={toggleFilters}
              >
                筛选 {filtersExpanded ? <UpOutlined /> : <DownOutlined />}
              </Button>
            </Badge>
          </Col>
        </Row>
        {filtersExpanded ? <div id="maintenance-home-filters" role="region" aria-label="项目筛选条件">
        <Row gutter={[16, 12]} style={{ marginTop: 16 }}>
          <Col xs={24} sm={12} lg={6}>
          <Text type="secondary">业务类型</Text>
          {/* 业务类型（2026-09-08）：独立一维，与期限状态叠加。多选，默认全选＝不排除。 */}
          <Select
            mode="multiple"
            allowClear
            data-testid="business-type-filter"
            maxTagCount="responsive"
            placeholder="全部业务类型"
            aria-label="业务类型筛选"
            style={{ width: "100%", marginTop: 4 }}
            value={businessTypes}
            onChange={(value) => patchParams({
              business_type: boardBusinessTypeParam(value as BoardBusinessTypeCode[]),
            })}
            options={BOARD_BUSINESS_TYPE_CODES.map((code) => ({
              label: BOARD_BUSINESS_TYPE_LABELS[code],
              value: code,
            }))}
          />
          </Col>
          {canViewRatio ? <Col xs={24} sm={12} lg={5}>
          <Text type="secondary">项目状态</Text>
          <Select
            allowClear
            placeholder="全部状态"
            aria-label="项目状态筛选"
            style={{ width: "100%", marginTop: 4 }}
            value={status}
            onChange={(value) => patchParams({ status: (value as CardStatus | undefined) ?? null })}
            options={[
              { label: "正常", value: "normal" },
              { label: "提醒", value: "warning" },
              { label: "报警", value: "alert" },
            ]}
          />
          </Col> : null}
          <Col xs={24} sm={12} lg={5}>
          <Text type="secondary">排序方式</Text>
          <Select
            aria-label="项目排序"
            style={{ width: "100%", marginTop: 4 }}
            value={sort}
            onChange={(value) => patchParams({
              sort: value === defaultSort ? null : String(value),
            })}
            options={sortOptions}
          />
          </Col>
          <Col xs={24} sm={canViewRatio ? 12 : 24} lg={canViewRatio ? 8 : 13}>
          <Text type="secondary">关键词</Text>
          <Input.Search
            allowClear
            placeholder="搜项目名 / XSDD 单号 / 销售姓名"
            aria-label="项目关键词"
            style={{ width: "100%", marginTop: 4 }}
            value={searchInput}
            onChange={(event) => setSearchInput(event.target.value)}
            onSearch={(value) => patchParams({ q: value.trim() || null })}
          />
          </Col>
        </Row>
        </div> : null}
        {activeFilterCount > 0 ? (
          <Space wrap size={[0, 8]} role="group" aria-label="已应用筛选条件" style={{ marginTop: 16 }}>
            {activeBusinessTypes.map((code) => (
              <Tag
                key={code}
                closable
                closeIcon={<button type="button" aria-label={`移除业务类型：${BOARD_BUSINESS_TYPE_LABELS[code]}`}
                  style={{ border: 0, background: "none", color: "inherit", padding: 0 }}>×</button>}
                onClose={() => patchParams({
                  business_type: boardBusinessTypeParam(
                    businessTypes.filter((value) => value !== code)),
                })}
                style={{ ...TAG_STYLES.info, borderRadius: 16 }}
              >业务类型：{BOARD_BUSINESS_TYPE_LABELS[code]}</Tag>
            ))}
            {status ? <Tag closable
              closeIcon={<button type="button" aria-label="移除状态筛选" style={{ border: 0, background: "none", color: "inherit", padding: 0 }}>×</button>}
              onClose={() => patchParams({ status: null })} style={{ ...TAG_STYLES.info, borderRadius: 16 }}>状态：{STATUS_LABELS[status]}</Tag> : null}
            {keyword.trim() ? <Tag closable
              closeIcon={<button type="button" aria-label="移除关键词筛选" style={{ border: 0, background: "none", color: "inherit", padding: 0 }}>×</button>}
              onClose={() => patchParams({ q: null })}
              style={{ ...TAG_STYLES.info, borderRadius: 16, maxWidth: "100%", whiteSpace: "normal", overflowWrap: "anywhere" }}
            >关键词：{keyword.trim()}</Tag> : null}
          </Space>
        ) : null}
      </Card>

      {hiddenByBusinessType > 0 ? (
        <Alert
          type="info"
          showIcon
          message={`已按业务类型隐藏 ${hiddenByBusinessType} 个项目`}
          action={
            <Button
              size="small"
              type="link"
              onClick={() => patchParams({ business_type: null })}
            >
              查看全部
            </Button>
          }
        />
      ) : null}

      {error ? (
        <Alert
          type="error"
          showIcon
          message={error.message}
          action={
            <Button size="small" onClick={retry}>重试</Button>
          }
        />
      ) : null}

      {/* 宽屏一行最多五张，窄屏按内容宽度逐步减列。 */}
      <div style={{ display: "grid", gap: 12, gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, max(220px, 19%)), 1fr))" }}>
        {rows.map((row) => <ProjectCard key={row.project_id} row={row}
          onEnter={rememberPosition} />)}
      </div>

      {!rows.length && !loading && !error ? (
        <Empty
          description={
            businessTypes.length > 0
            && businessTypes.length < BOARD_BUSINESS_TYPE_CODES.length
              ? "没有符合条件的项目；多数存量项目尚未标注业务类型，请勾上「未标注」或清空业务类型筛选再看"
              : lifecycle === "missing"
                ? "没有符合条件的项目"
                : "没有符合条件的项目；若项目台账尚未导入，项目周期无从判定，请切换「期限缺失」查看"
          }
        />
      ) : null}

      <div ref={sentinel} style={{ textAlign: "center", padding: 12 }}>
        {loading ? <Spin /> : null}
        {done && rows.length && !loading && !error ? (
          <Text type="secondary" style={{ fontSize: 12 }}>
            已到底
          </Text>
        ) : null}
      </div>
    </Space>
  );
}

export default MaintenanceHomePage;
