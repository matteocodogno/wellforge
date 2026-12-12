import { describe, expect, it } from "vitest";
import { greet } from "./greeting";

describe("greet", () => {
  it("greets a named person", () => {
    expect(greet("Ada")).toBe("hello Ada");
  });
  it("trims the name", () => {
    expect(greet("  Ada ")).toBe("hello Ada");
  });
  it("falls back when the name is blank", () => {
    expect(greet("   ")).toBe("hello");
  });
});
