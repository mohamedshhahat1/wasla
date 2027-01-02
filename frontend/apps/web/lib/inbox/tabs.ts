import type { InboxView } from "./view";

/** The list's six quick views (ADR-206); the other filters stay behind "More filters". */
export type InboxTab = "open" | "waiting" | "unread" | "mine" | "unassigned" | "closed";

/** The tab a view stands on, or none (every status, or one behind "More filters"). */
export function tabOf(view: InboxView): InboxTab | null {
  if (view.waiting) return "waiting";
  if (view.unread) return "unread";
  if (view.assignedTo === "me") return "mine";
  if (view.assignedTo === "none") return "unassigned";
  if (view.status === "closed") return "closed";
  return view.status === null ? "open" : null;
}

/** The view a tab opens: its own rule alone, keeping who handles it and the priority. */
export function viewOfTab(tab: InboxTab, view: InboxView): InboxView {
  return {
    ...view,
    status: tab === "closed" ? "closed" : null,
    assignedTo: tab === "mine" ? "me" : tab === "unassigned" ? "none" : null,
    unread: tab === "unread",
    waiting: tab === "waiting",
  };
}
