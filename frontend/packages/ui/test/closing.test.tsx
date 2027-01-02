/**
 * A panel stays on the screen while it closes, and what is in it can still be pressed: the second
 * click of a double click ran the action again. Each kind of panel that holds actions takes one press,
 * and takes the next one when it is opened again.
 */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useState, type ReactElement, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  Button,
  CommandPanel,
  ConfirmDialog,
  Dialog,
  DropdownMenu,
  Input,
  Popover,
  Select,
  SidePanel,
  SwitcherMenu,
} from "../src";

const ran = vi.fn();

/** The closing animation, which jsdom does not load: a closed panel stays until it ends. */
function closingTakesTime() {
  document.head.insertAdjacentHTML(
    "beforeend",
    '<style data-closing>[data-state="closed"] { animation-name: closing; }</style>',
  );
}

beforeEach(() => {
  closingTakesTime();
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
afterEach(() => {
  document.head.querySelector("[data-closing]")?.remove();
  ran.mockClear();
});

/** What a screen does: the action runs and the panel is closed. */
function Closes({
  children,
}: {
  children: (open: boolean, setOpen: (open: boolean) => void, run: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(true);
  return (
    <>
      <button onClick={() => setOpen(true)}>Open again</button>
      {children(open, setOpen, () => {
        ran();
        setOpen(false);
      })}
    </>
  );
}

/** Radix places a popover or a menu a moment after it opens, and animates it only then. */
const open = async (panel: ReactElement) => {
  render(panel);
  await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
};
const button = (name: string) => screen.getByRole("button", { name, hidden: true });
const item = (name: string) => screen.getByRole("menuitem", { name, hidden: true });

function pressTwice(target: HTMLElement) {
  fireEvent.click(target);
  expect(ran).toHaveBeenCalledTimes(1);
  // Still there, and closing.
  expect(target.isConnected).toBe(true);
  expect(target.closest('[data-state="closed"]')).not.toBeNull();
  fireEvent.click(target);
  expect(ran).toHaveBeenCalledTimes(1);
}

describe("a closing panel takes no press", () => {
  const panels: Array<[string, ReactElement]> = [
    [
      "a dialog",
      <Closes key="dialog">
        {(open, setOpen, run) => (
          <Dialog
            open={open}
            onOpenChange={setOpen}
            title="Send"
            closeLabel="Close"
            footer={<Button onClick={run}>Act</Button>}
          />
        )}
      </Closes>,
    ],
    [
      "a side panel",
      <Closes key="side">
        {(open, setOpen, run) => (
          <SidePanel
            title="Details"
            variant="drawer"
            open={open}
            onOpenChange={setOpen}
            closeLabel="Close"
          >
            <Button onClick={run}>Act</Button>
          </SidePanel>
        )}
      </Closes>,
    ],
    [
      "a popover",
      <Closes key="popover">
        {(open, setOpen, run) => (
          <Popover
            dir="ltr"
            label="Account"
            trigger={<button>Account</button>}
            open={open}
            onOpenChange={setOpen}
          >
            <Button onClick={run}>Act</Button>
          </Popover>
        )}
      </Closes>,
    ],
  ];

  it.each(panels)("%s, and takes one again when it is opened again", async (_what, panel) => {
    await open(panel);
    pressTwice(button("Act"));
    fireEvent.click(button("Open again"));
    fireEvent.click(button("Act"));
    expect(ran).toHaveBeenCalledTimes(2);
  });

  it("a form in a dialog, sent with Enter", async () => {
    await open(
      <Closes>
        {(open, setOpen, run) => (
          <Dialog open={open} onOpenChange={setOpen} title="New" closeLabel="Close">
            <form
              onSubmit={(event) => {
                event.preventDefault();
                run();
              }}
            >
              <Input aria-label="Name" />
            </form>
          </Dialog>
        )}
      </Closes>,
    );
    const form = screen.getByRole("textbox").closest("form")!;
    fireEvent.submit(form);
    expect(form.isConnected).toBe(true);
    fireEvent.submit(form);
    expect(ran).toHaveBeenCalledTimes(1);
  });

  it("a menu", async () => {
    await open(
      <DropdownMenu
        defaultOpen
        trigger={<button>Assign</button>}
        items={[{ type: "item", key: "me", label: "Assign to me", onSelect: ran }]}
      />,
    );
    pressTwice(item("Assign to me"));
  });

  it("a submenu, which closes with the menu it belongs to", async () => {
    await open(
      <DropdownMenu
        defaultOpen
        trigger={<button>More</button>}
        items={[
          {
            type: "submenu",
            key: "priority",
            label: "Priority",
            items: [{ type: "item", key: "high", label: "High", onSelect: ran }],
          },
        ]}
      />,
    );
    fireEvent.click(item("Priority"));
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
    pressTwice(item("High"));
  });

  it("the workspace switcher", async () => {
    await open(
      <SwitcherMenu
        defaultOpen
        label="Workspace"
        current={null}
        workspaces={[]}
        onSelect={() => undefined}
        actions={[{ key: "new", label: "New workspace", onSelect: ran }]}
      />,
    );
    pressTwice(item("New workspace"));
  });
});

describe("ConfirmDialog while its action runs", () => {
  const confirm = (busy: boolean) => (
    <ConfirmDialog
      open
      busy={busy}
      title="Delete"
      closeLabel="Close"
      confirmationText="acme"
      confirmationLabel="Type acme"
      confirmLabel="Delete it"
      cancelLabel="Cancel"
      onConfirm={ran}
    />
  );

  it("says it is busy, takes no second press and keeps the focus", () => {
    const { rerender } = render(confirm(false));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "acme" } });
    const target = button("Delete it") as HTMLButtonElement;
    target.focus();
    fireEvent.click(target);
    rerender(confirm(true));
    expect(target).toHaveAttribute("aria-busy", "true");
    expect(target.disabled).toBe(false);
    expect(target).toHaveFocus();
    fireEvent.click(target);
    expect(ran).toHaveBeenCalledTimes(1);
    rerender(confirm(false));
    fireEvent.click(target);
    expect(ran).toHaveBeenCalledTimes(2);
  });
});

describe("the focus after a panel has closed", () => {
  /** Gone at once: what is asked here is where the focus is once it has. */
  beforeEach(() => {
    document.head.querySelector("[data-closing]")?.remove();
    // jsdom has neither, and a select calls both.
    for (const [name, value] of [
      ["scrollIntoView", () => undefined],
      ["hasPointerCapture", () => false],
    ] as const) {
      if (!(name in Element.prototype)) {
        Object.defineProperty(Element.prototype, name, { configurable: true, value });
      }
    }
  });
  const settled = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
  const opener = () => document.querySelector<HTMLElement>("[data-opener] button")!;

  const panels: Array<[string, ReactElement, () => void]> = [
    [
      "a select",
      <Select
        key="select"
        aria-labelledby="owner"
        defaultOpen
        options={[
          { value: "none", label: "Nobody" },
          { value: "mate", label: "Mate" },
        ]}
      />,
      () => fireEvent.keyDown(screen.getByRole("option", { name: "Mate" }), { key: "Enter" }),
    ],
    [
      "a menu",
      <DropdownMenu
        key="menu"
        defaultOpen
        trigger={<button>Assign</button>}
        items={[{ type: "item", key: "me", label: "Assign to me", onSelect: ran }]}
      />,
      () => fireEvent.click(item("Assign to me")),
    ],
    [
      "the workspace switcher",
      <SwitcherMenu
        key="switcher"
        defaultOpen
        label="Workspace"
        current={null}
        workspaces={[]}
        onSelect={() => undefined}
        actions={[{ key: "new", label: "New workspace", onSelect: ran }]}
      />,
      () => fireEvent.click(item("New workspace")),
    ],
    [
      "a popover",
      <Popover
        key="popover"
        dir="ltr"
        defaultOpen
        label="Account"
        trigger={<button>Account</button>}
      >
        <button>Act</button>
      </Popover>,
      () => fireEvent.keyDown(button("Act"), { key: "Escape" }),
    ],
    [
      "a dialog",
      <Dialog
        key="dialog"
        defaultOpen
        trigger={<button>Send</button>}
        title="Send"
        closeLabel="Close"
      />,
      () => fireEvent.click(button("Close")),
    ],
  ];
  const show = (panel: ReactElement) =>
    open(
      <>
        <div data-opener="">{panel}</div>
        <textarea aria-label="Note" />
      </>,
    );

  it.each(panels)("%s leaves it in the field the user moved on to", async (_what, panel, close) => {
    await show(panel);
    const note = screen.getByRole("textbox", { name: "Note", hidden: true });
    close();
    note.focus();
    await settled();
    expect(document.activeElement).toBe(note);
  });

  it.each(panels)("%s gives it back to what opened it otherwise", async (_what, panel, close) => {
    await show(panel);
    close();
    await settled();
    const trigger = opener() ?? document.querySelector("[data-opener] [role=combobox]");
    expect(document.activeElement).toBe(trigger);
  });

  it.each(panels.slice(0, 3))(
    "%s does not take it when the pointer passes over it as it closes",
    async (_what, panel, close) => {
      closingTakesTime();
      await show(panel);
      const note = screen.getByRole("textbox", { name: "Note", hidden: true });
      const entry =
        screen.queryByRole("option", { name: "Mate" }) ?? screen.getAllByRole("menuitem")[0]!;
      close();
      note.focus();
      expect(entry.isConnected).toBe(true);
      fireEvent.pointerMove(entry, { pointerType: "mouse" });
      expect(document.activeElement).toBe(note);
    },
  );
});

describe("the focus after a panel without a trigger of its own", () => {
  function Opens({ children }: { children: (open: boolean, close: () => void) => ReactNode }) {
    const [open, setOpen] = useState(false);
    return (
      <>
        <button onClick={() => setOpen(true)}>The row</button>
        {children(open, () => setOpen(false))}
      </>
    );
  }
  const panels: Array<[string, ReactElement]> = [
    [
      "a drawer",
      <Opens key="1">
        {(open, close) => (
          <SidePanel
            title="Details"
            variant="drawer"
            open={open}
            onOpenChange={close}
            closeLabel="x"
          >
            <p>Words</p>
          </SidePanel>
        )}
      </Opens>,
    ],
    [
      "a drawer taken off the page at once",
      <Opens key="2">
        {(open, close) =>
          open ? (
            <SidePanel title="Details" variant="drawer" open onOpenChange={close} closeLabel="x">
              <p>Words</p>
            </SidePanel>
          ) : null
        }
      </Opens>,
    ],
    [
      "the search",
      <Opens key="3">
        {(open, close) => (
          <CommandPanel
            open={open}
            onOpenChange={close}
            title="Search"
            placeholder="Search"
            query=""
            onQueryChange={() => undefined}
            groups={[]}
            busyText={null}
            emptyText="Nothing"
          />
        )}
      </Opens>,
    ],
  ];

  it.each(panels)("goes back to what opened %s", async (_name, panel) => {
    document.head.querySelector("[data-closing]")?.remove();
    render(panel);
    const row = screen.getByRole("button", { name: "The row" });
    row.focus();
    fireEvent.click(row);
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(document.activeElement).not.toBe(row);
    fireEvent.keyDown(document.activeElement!, { key: "Escape" });
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(row);
  });
});
