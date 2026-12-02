// 负样本：测试文件中的中文不应被国际化
import { describe, expect, it } from "vitest";

describe("negative", () => {
  it("does not internationalise test copy", () => {
    expect(statusText("ok")).toBe("正常");
  });
});
