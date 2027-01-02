/** The dashboard's chart and the phone's bar: words stay words, at a size a phone can show. */
import { render, screen } from "@testing-library/react";
import { Target } from "lucide-react";
import { expect, it } from "vitest";

import { BarSeries, LineSeries, NavDock, RoleBadge } from "../src/index";

it("the chart's numbers and days stand outside the drawing that stretches", () => {
  const days = ["20 ديسمبر", "21 ديسمبر", "22 ديسمبر"];
  render(
    <LineSeries
      caption="Messages"
      points={days.map((day, index) => ({ label: day, first: index * 2, second: index }))}
      firstLabel="Received"
      secondLabel="Sent"
      dayLabel="Day"
      ticks={[0, 2]}
      formatValue={String}
    />,
  );
  const figure = document.querySelector("[data-line-series]")!;
  expect(figure.querySelector("svg text")).toBeNull();
  // Each day is its own isolated run, so an Arabic date is not turned round in a left-to-right chart.
  const shown = [...figure.querySelectorAll('[aria-hidden="true"] bdi')];
  expect(shown.map((day) => day.textContent)).toEqual([days[0], days[2]]);
  expect(figure.querySelectorAll("tbody tr")).toHaveLength(3);
});

it("the phone's bar shows a place's short name, and is read out by the whole one", () => {
  const item = { href: "/leads", icon: Target, iconName: "Target" };
  render(
    <ul>
      <NavDock
        items={[
          { ...item, key: "a", label: "العملاء المحتملون", shortLabel: "المحتملون" },
          { ...item, key: "b", label: "الرئيسية" },
        ]}
      />
    </ul>,
  );
  const [leads, home] = screen.getAllByRole("link");
  expect(leads!.querySelector('[aria-hidden="true"]:not(svg)')!.textContent).toBe("المحتملون");
  expect(screen.getByRole("link", { name: "العملاء المحتملون" })).toBe(leads);
  expect(home!.textContent).toBe("الرئيسية");
});

it("a day's place in the chart does not hang on the direction of its own words", () => {
  const days = ["20 ديسمبر", "21 ديسمبر"];
  render(
    <LineSeries
      caption="Messages"
      points={days.map((label) => ({ label, first: 1, second: 0 }))}
      firstLabel="Received"
      secondLabel="Sent"
      dayLabel="Day"
      ticks={[0, 1]}
      formatValue={String}
    />,
  );
  for (const day of document.querySelectorAll('[aria-hidden="true"] bdi')) {
    expect(day.getAttribute("style")).toBeNull();
    expect(day.parentElement!.style.insetInlineStart).toMatch(/%$/);
  }
});

it("two days of use are two bars with their days and their highest number, not two walls", () => {
  render(
    <BarSeries
      title="Messages a day"
      points={[
        { label: "Jan 1", value: 2, valueText: "2" },
        { label: "Jan 2", value: 8, valueText: "8" },
      ]}
      dayLabel="Day"
      valueLabel="Messages"
      showTable="Table"
      showChart="Chart"
      emptyText="None"
    />,
  );
  const chart = document.querySelector("[data-series-chart]")!;
  const drawing = Number(chart.querySelector("svg")!.getAttribute("viewBox")!.split(" ")[2]);
  const bars = [...chart.querySelectorAll("rect")].map((bar) => Number(bar.getAttribute("width")));
  expect(bars).toHaveLength(2);
  expect(Math.max(...bars)).toBeLessThan(drawing / 12);
  expect([...chart.children].map((part) => part.tagName + part.textContent)).toEqual(
    expect.arrayContaining(["SPAN8", "SPANJan 1Jan 2"]),
  );
});

it("the owner's badge is written in the colour made for its ground", () => {
  render(<RoleBadge tone="owner">Owner</RoleBadge>);
  expect(screen.getByText("Owner").className).toContain("text-on-primary");
});
