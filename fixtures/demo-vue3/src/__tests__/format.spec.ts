import { describe, expect, it } from "vitest";
import { clamp } from "../utils/format";

describe("clamp", () => {
  it("keeps values inside the range", () => {
    expect(clamp(5, 0, 10)).toBe(5);
    expect(clamp(-1, 0, 10)).toBe(0); // 负样本：测试断言
  });
});
