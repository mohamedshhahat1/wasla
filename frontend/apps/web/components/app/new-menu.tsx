"use client";

import { BookOpenText, Bot, Plus, RadioTower, Target, UserPlus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { useState } from "react";

import { Button, DropdownMenu, Icon, type MenuEntry } from "@wasla/ui";

import { leaveFor } from "../../lib/leave";
import { isAdminRole } from "../../lib/team/rules";
import { LeadCreateDialog } from "../customers/lead-create-dialog";
import { useWorkspace } from "./workspace-context";

/** "New": what a person can start from anywhere; an entry a role may not use is absent. */
export function NewMenu() {
  const t = useTranslations("app.frame");
  const router = useRouter();
  const { role } = useWorkspace();
  const [lead, setLead] = useState(false);
  const items: MenuEntry[] = [
    {
      type: "item",
      key: "lead",
      label: t("newLead"),
      icon: Target,
      iconName: "Target",
      onSelect: () => setLead(true),
    },
    ...(isAdminRole(role)
      ? ([
          {
            type: "item",
            key: "invite",
            label: t("newInvite"),
            icon: UserPlus,
            iconName: "UserPlus",
            onSelect: () => leaveFor(() => router.push("/team/invitations")),
          },
          { type: "separator", key: "line" },
          {
            type: "item",
            key: "channel",
            label: t("newChannel"),
            icon: RadioTower,
            iconName: "RadioTower",
            onSelect: () => leaveFor(() => router.push("/channels")),
          },
          {
            type: "item",
            key: "agent",
            label: t("newAgent"),
            icon: Bot,
            iconName: "Bot",
            onSelect: () => leaveFor(() => router.push("/ai/agents")),
          },
          {
            type: "item",
            key: "knowledge",
            label: t("newKnowledge"),
            icon: BookOpenText,
            iconName: "BookOpenText",
            onSelect: () => leaveFor(() => router.push("/knowledge")),
          },
        ] satisfies MenuEntry[])
      : []),
  ];
  return (
    <>
      <DropdownMenu
        align="end"
        items={items}
        trigger={
          <Button data-new-menu="" className="max-md:size-bar">
            <Icon icon={Plus} name="Plus" size={18} />
            <span className="max-md:sr-only">{t("new")}</span>
          </Button>
        }
      />
      {lead ? <LeadCreateDialog open onOpenChange={setLead} /> : null}
    </>
  );
}
