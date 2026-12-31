import type { InboxView } from "./view";

/** The list's five quick views (ADR-206); the other filters stay behind "More filters". */
export type InboxTab = "all" | "unread" | "mine" | "unassigned" | "closed";

export function tabOf(view: InboxView): InboxTab {
  if (view.unread) return "unread";
  if (view.assignedTo === "me") return "mine";
  if (view.assignedTo === "none") return "unassigned";
  if (view.status === "closed") return "closed";
  return "all";
}

/** The view a tab opens: its own rule alone, keeping who handles it and the priority. */
export function viewOfTab(tab: InboxTab, view: InboxView): InboxView {
  return {
    ...view,
    status: tab === "closed" ? "closed" : null,
    assignedTo: tab === "mine" ? "me" : tab === "unassigned" ? "none" : null,
    unread: tab === "unread",
  };
}
