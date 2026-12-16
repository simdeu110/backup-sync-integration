import { useEffect, useState, useSyncExternalStore } from "react"

import type { OpenNode } from "@/components/CardPing"
import { EmptyState } from "@/components/EmptyState"
import { Flag } from "@/components/Flag"
import { SearchIcon, ServerIcon } from "@/components/icons"
import { NodeCard } from "@/components/NodeCard"
import { NodeTable } from "@/components/NodeTable"
import { Toolbar, type View } from "@/components/Toolbar"
import { api, type BackupSummary, type Node } from "@/lib/api"
import { countryName } from "@/lib/countries"
import type { Rates } from "@/lib/cost"
import { NO_FILTERS, STATUSES, type Filters, type Status } from "@/lib/filter"
import { cn } from "@/lib/utils"

// The table is 68 rem wide; below 1280 px it was cut off at its right edge, so
// there the table view falls back to cards.
const WIDE = matchMedia("(min-width: 1280px)")

/**
 * Whether the window is wide enough for the table. Read in script rather than
 * left to CSS: hiding the view not in use with `hidden lg:block` kept both
 * mounted, and every push re-rendered thirty cards nobody could see.
 */
function useWide() {
  return useSyncExternalStore(
    (notify) => {
      WIDE.addEventListener("change", notify)
      return () => WIDE.removeEventListener("change", notify)
    },
    () => WIDE.matches,
  )
}

/**
 * The nodes, on the paper below the pond: a heading row -- the count, the group
 * tabs once the operator has grouped anything, search and order at its end --
 * and the cards under it.
 */
export function NodeList({ nodes, groups, ungrouped, group, shown, counts, filters, onFilters, onOpen, onPrefetch, toolbar, price, ping, rates, primary, view, onView }: {
  /** How many nodes are in each state, of those the group and country leave. */
  counts: Record<Status, number>
  /** Every node, in the operator's order. */
  nodes: Node[]
  groups: string[]
  ungrouped: number
  /** The group tab in force: null for all of them, "" for the ungrouped. */
  group: string | null
  /** What the filters leave, in the order picked. */
  shown: Node[]
  filters: Filters
  onFilters: (filters: Filters) => void
  onOpen: OpenNode
  onPrefetch?: () => void
  toolbar: boolean
  price: boolean
  ping: boolean
  rates: Rates
  primary: "CNY" | "USD"
  view: View
  onView: (view: View) => void
}) {
  const narrowed = filters.group !== null || filters.region !== null || filters.query.trim() !== "" || filters.status !== null
  // A state no node is in has nothing to show, and is left out -- unless it is
  // the one picked, which stays so it can be let go of.
  const states = STATUSES.filter(([key]) => counts[key] > 0 || filters.status === key)
  const tabs = [
    [null, "全部", nodes.length] as const,
    ...groups.map((g) => [g, g, nodes.filter((n) => n.group === g).length] as const),
    ...(ungrouped && groups.length ? [["", "未分组", ungrouped] as const] : []),
  ]
  // A hub that has never filled in a price would otherwise show 免费 on every card.
  const priced = price && nodes.some((n) => n.price > 0)
  // Whether the cards keep a line for the operator's remark: on all of them if
  // any shown has one, so the rows line up, and on none otherwise.
  const remarks = shown.some((n) => n.public_remark)
  const wide = useWide()
  const [backupSummaries, setBackupSummaries] = useState<Record<number, BackupSummary[]>>({})
  useEffect(() => {
    let active = true
    let timer: ReturnType<typeof setInterval> | undefined
    const load = () => api<{ summaries: BackupSummary[] }>("/backup/summaries")
      .then(({ summaries }) => {
        if (!active) return
        const grouped: Record<number, BackupSummary[]> = {}
        for (const item of summaries ?? []) (grouped[item.node_id] ??= []).push(item)
        setBackupSummaries(grouped)
      })
      .catch(() => { /* Backup status is supplementary; keep the node list usable. */ })
    void load()
    timer = setInterval(() => { void load() }, 60_000)
    return () => { active = false; if (timer) clearInterval(timer) }
  }, [])
  const shownWithBackup = shown.map((node) => ({ ...node, backup_summaries: backupSummaries[node.id] ?? [] }))

  return (
    <>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
        <h2 className="flex items-baseline gap-2 text-base font-medium">
          节点
          <span className="tnum text-sm font-normal text-muted-foreground">
            {shown.length === nodes.length ? nodes.length : `${shown.length} / ${nodes.length}`}
          </span>
        </h2>
        {/* Group tabs appear only once the operator has grouped something, so
            a hub without groups keeps the page it always had. There may be
            dozens: the strip scrolls within itself. */}
        {groups.length > 0 && (
          <div role="group" aria-label="分组" className="flex max-w-full min-w-0 gap-0.5 overflow-x-auto rounded-lg bg-secondary/70 p-0.5">
            {tabs.map(([value, label, count]) => (
              <button
                // Group names are free text, so they carry a prefix no key of
                // the 全部 tab can share.
                key={value === null ? "*" : `=${value}`}
                aria-pressed={group === value}
                onClick={() => onFilters({ ...filters, group: value, region: null })}
                className={cn(
                  "inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-sm transition-colors max-sm:h-9",
                  group === value ? "bg-card font-medium shadow-xs" : "text-muted-foreground hover:text-foreground",
                )}
              >
                {label}
                <span className="tnum text-xs text-muted-foreground">{count}</span>
              </button>
            ))}
          </div>
        )}
        {/* Active country filter chip, so a reader scrolled past the globe can
            see and clear the region filter in place. */}
        {filters.region !== null && (
          <button
            type="button"
            onClick={() => onFilters({ ...filters, region: null })}
            data-tip="清除地区筛选"
            className="inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-full border border-foreground/50 bg-secondary px-2.5 text-xs text-foreground transition-colors hover:border-foreground/70 max-sm:h-9 max-sm:px-3"
          >
            <Flag code={filters.region} className="h-2.5 w-3.5 rounded-[2px]" />
            {countryName(filters.region)}
            <span className="ml-0.5 text-muted-foreground" aria-hidden>×</span>
          </button>
        )}
        {/* The chips grow to a fingertip's height on a phone; 28px is enough
            for a pointer, not for a thumb. */}
        {states.length > 0 && (
          <div role="group" aria-label="状态" className="flex flex-wrap items-center gap-1.5">
            {states.map(([key, label]) => {
              const on = filters.status === key
              return (
                <button
                  key={key}
                  aria-pressed={on}
                  onClick={() => onFilters({ ...filters, status: on ? null : key })}
                  className={cn(
                    "inline-flex h-7 items-center gap-1.5 rounded-full border px-2.5 text-xs transition-colors max-sm:h-9 max-sm:px-3",
                    on
                      ? "border-foreground/50 bg-secondary text-foreground"
                      : "text-muted-foreground hover:border-ring hover:text-foreground",
                  )}
                >
                  <span className={cn("size-1.5 rounded-full", key === "offline" || key === "traffic" ? "bg-hot" : key === "expiring" ? "bg-warn" : "bg-muted-foreground")} />
                  {label}
                  <span className="tnum">{counts[key]}</span>
                </button>
              )
            })}
          </div>
        )}
        {toolbar && nodes.length > 1 && (
          <Toolbar
            query={filters.query}
            sort={filters.sort}
            ping={ping}
            onQuery={(query) => onFilters({ ...filters, query })}
            onSort={(sort) => onFilters({ ...filters, sort })}
            view={view}
            onView={onView}
          />
        )}
      </div>

      {nodes.length === 0 ? (
        <div className="py-10">
          <EmptyState icon={ServerIcon} title="还没有节点">在 hub 后台添加节点并装好 agent，节点上报后会出现在这里。</EmptyState>
        </div>
      ) : shown.length === 0 ? (
        <div className="py-10">
          <EmptyState
            icon={SearchIcon}
            title={filters.query.trim() ? `没有名称或备注含「${filters.query.trim()}」的节点` : "没有符合条件的节点"}
            action={narrowed ? { label: "清除筛选", onClick: () => onFilters({ ...NO_FILTERS, sort: filters.sort }) } : undefined}
          >
            {narrowed ? `换个关键词或筛选条件，或清除筛选看全部 ${nodes.length} 台。` : undefined}
          </EmptyState>
        </div>
      ) : view === "table" && wide ? (
        // onOpen goes to every row as it is, never wrapped per row: App keeps it
        // stable, so a row whose node did not change is skipped on a push.
        <div onPointerEnter={onPrefetch} onFocus={onPrefetch}>
          <NodeTable nodes={shownWithBackup} price={priced} ping={ping} rates={rates} primary={primary} onOpen={onOpen} />
        </div>
      ) : (
        <div className="grid items-stretch gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4" onPointerEnter={onPrefetch} onFocus={onPrefetch}>
          {shownWithBackup.map((n) => (
            <NodeCard key={n.id} node={n} price={priced} remarks={remarks} rates={rates} primary={primary} onOpen={onOpen} />
          ))}
        </div>
      )}
    </>
  )
}
