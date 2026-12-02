package com.example.scenario.service;

import org.springframework.stereotype.Service;

@Service
public class ScenarioService {

    public String statusText(String status) {
        switch (status) {
            case "ok":
                return "正常";
            case "disabled":
                return "已停用";
            default:
                return "未知状态";
        }
    }

    public String formatAmount(int amount) {
        return String.format("金额：%d 元", amount);
    }
}
