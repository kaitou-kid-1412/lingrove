import { describe, it, expect } from "vitest";
import { getStatusText } from "../utils/helpers";

// 负样本：测试文件中的断言文案不应被国际化
describe("helpers", () => {
  it("returns status text", () => {
    expect(getStatusText("active")).toBe("启用");
    expect(getStatusText("nope")).toBe("未知");
  });
});
