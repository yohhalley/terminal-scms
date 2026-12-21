// TL review n-2 (D-125): pin the map's fallback when the React bundle fails to
// run (mutant M4b survived before). With the flag on, the template hands the
// drawn map a navigate option that calls window.OesReactConsoleSpike.navigate
// when the bundle ran, and otherwise loads the URL, so a map click still
// reloads with ?equipment=<id>. The option is taken from the real template.
import { describe, expect, it } from "vitest";
import templateSource from "../../execution/templates/execution/equipment_console.html?raw";

interface FakeWindow {
  OesReactConsoleSpike?: { navigate(url: string): void };
  location: { href: string };
}

let fakeWindow: FakeWindow;

function templateNavigate(): (url: string) => void {
  const match = templateSource.match(/navigate: function \(url\) \{.*\},\n/);
  if (!match) throw new Error("navigate option not found in equipment_console.html");
  const factory = new Function("window", "return { " + match[0] + " };") as (w: FakeWindow) => { navigate: (url: string) => void };
  return factory(fakeWindow).navigate;
}

describe("n-2: map navigate fallback when the React bundle did not run", () => {
  it("without window.OesReactConsoleSpike the map click loads the URL", () => {
    fakeWindow = { location: { href: "/equipment/" } };
    templateNavigate()("/equipment/?equipment=3");
    expect(fakeWindow.location.href).toBe("/equipment/?equipment=3");
  });

  it("with window.OesReactConsoleSpike the map click selects in React and does not load", () => {
    const seen: string[] = [];
    fakeWindow = { OesReactConsoleSpike: { navigate: (url) => seen.push(url) }, location: { href: "/equipment/" } };
    templateNavigate()("/equipment/?equipment=3");
    expect(seen).toEqual(["/equipment/?equipment=3"]);
    expect(fakeWindow.location.href).toBe("/equipment/");
  });
});
