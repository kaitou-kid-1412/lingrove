import { describe, expect, it } from "vitest";

describe("negative", () => {
  it("keeps test copy", () => {
    expect("正常").toBe("正常");
  });
});
