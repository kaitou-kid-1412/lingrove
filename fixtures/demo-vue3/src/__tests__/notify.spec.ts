import { describe, expect, it } from "vitest";
import { toastDeleted } from "../utils/notify";

// 负样本：测试断言
describe("notify", () => {
  it("returns a deletion hint", () => {
    expect(toastDeleted()).toBe("已删除，可在回收站恢复");
  });
});
