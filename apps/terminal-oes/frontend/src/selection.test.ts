import { afterEach, describe, expect, it, vi } from "vitest";
import { createSelection, parseEquipmentId, urlWithEquipment } from "./selection";

describe("selection", () => {
  afterEach(() => window.history.replaceState(null, "", "/equipment/"));

  it("reads ?equipment=<id> and ignores anything else", () => {
    expect(parseEquipmentId("?equipment=12")).toBe(12);
    expect(parseEquipmentId("?site_id=3&equipment=7")).toBe(7);
    expect(parseEquipmentId("?equipment=abc")).toBeNull();
    expect(parseEquipmentId("?equipment=0")).toBeNull();
    expect(parseEquipmentId("")).toBeNull();
  });

  it("sets or removes ?equipment and keeps the other parameters", () => {
    expect(urlWithEquipment("http://h/equipment/?site_id=3", 5)).toBe("/equipment/?site_id=3&equipment=5");
    expect(urlWithEquipment("http://h/equipment/?site_id=3&equipment=5", 8)).toBe("/equipment/?site_id=3&equipment=8");
    expect(urlWithEquipment("http://h/equipment/?equipment=5", null)).toBe("/equipment/");
  });

  it("keeps the URL in sync with replaceState only (no navigation, no new history entry)", () => {
    window.history.replaceState(null, "", "/equipment/?site_id=3");
    const push = vi.spyOn(window.history, "pushState");
    const replace = vi.spyOn(window.history, "replaceState");
    const selection = createSelection(window, null);
    const seen: Array<number | null> = [];
    selection.subscribe((id) => seen.push(id));
    selection.select(4);
    selection.select(4);
    selection.select(9);
    expect(seen).toEqual([4, 9]);
    expect(replace).toHaveBeenCalledTimes(2);
    expect(push).not.toHaveBeenCalled();
    expect(window.location.pathname + window.location.search).toBe("/equipment/?site_id=3&equipment=9");
  });
});
