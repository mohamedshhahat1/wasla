"use client";

import { Tabs as TabsPrimitive } from "radix-ui";
import type { ReactNode } from "react";

import { cn } from "../cn";
import { focusRing } from "./styles";

export interface TabItem {
  value: string;
  label: ReactNode;
  content: ReactNode;
  disabled?: boolean;
}

export interface TabsProps {
  items: TabItem[];
  defaultValue?: string;
  /** The tab list's accessible name. */
  label: string;
}

/**
 * The Tend segmented pill ("Broadcasts | Templates"): the tabs sit in a well, the active one is a
 * white pill with a soft shadow. Arrow keys follow the reading direction (Radix reads it from
 * Direction.Provider).
 */
export function Tabs({ items, defaultValue, label }: TabsProps) {
  return (
    <TabsPrimitive.Root defaultValue={defaultValue ?? items[0]?.value ?? ""}>
      <TabsPrimitive.List
        aria-label={label}
        className="inline-flex flex-wrap gap-1 rounded-full bg-secondary-subtle p-1"
      >
        {items.map((item) => (
          <TabsPrimitive.Trigger
            key={item.value}
            value={item.value}
            disabled={item.disabled ?? false}
            className={cn(
              "min-h-8 cursor-pointer rounded-full px-4 text-sm font-semibold text-text-muted",
              "hover:text-text",
              "data-[state=active]:bg-surface-raised data-[state=active]:text-text data-[state=active]:shadow-sm",
              "disabled:cursor-not-allowed",
              focusRing,
            )}
          >
            {item.label}
          </TabsPrimitive.Trigger>
        ))}
      </TabsPrimitive.List>
      {items.map((item) => (
        <TabsPrimitive.Content
          key={item.value}
          value={item.value}
          className={cn("pt-5", focusRing)}
        >
          {item.content}
        </TabsPrimitive.Content>
      ))}
    </TabsPrimitive.Root>
  );
}
