package com.example.scenario.controller;

import com.example.scenario.common.I18nUtils;
import com.example.scenario.dto.UserRequest;
import jakarta.validation.Valid;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/scenario")
public class ScenarioController {

    private static final Logger log = LoggerFactory.getLogger(ScenarioController.class);

    @GetMapping("/hello")
    public String hello() {
        log.info("查询问候语"); // 负样本：开发者日志
        return "你好，世界";
    }

    @PostMapping("/users")
    public String create(@RequestBody @Valid UserRequest request) {
        if (request.getUsername().equals("admin")) {
            throw new IllegalArgumentException("用户名已存在");
        }
        return String.format("用户 %s 创建成功", request.getUsername());
    }

    @GetMapping("/list")
    public String list() {
        List<String> rows = List.of();
        if (rows.isEmpty()) {
            return "暂无数据";
        }
        return String.format("共 %d 条记录", rows.size());
    }
}
