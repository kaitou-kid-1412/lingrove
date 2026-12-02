package com.example.demo.controller;

import com.example.demo.common.Result;
import com.example.demo.dto.UserRequest;
import com.example.demo.service.UserService;
import com.example.demo.service.User;
import jakarta.validation.Valid;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.web.bind.annotation.*;

@RestController
@RequestMapping("/users")
public class UserController {

    private static final Logger log = LoggerFactory.getLogger(UserController.class);

    private final UserService userService;

    public UserController(UserService userService) {
        this.userService = userService;
    }

    @GetMapping
    public Result<List<User>> list() {
        log.info("查询用户列表");  // 负样本：开发者日志
        return Result.ok(userService.findAll());
    }

    @GetMapping("/{id}")
    public Result<User> get(@PathVariable Long id) {
        return userService.findById(id)
                .map(Result::ok)
                .orElse(Result.fail("用户不存在"));
    }

    @PostMapping
    public Result<Void> create(@RequestBody @Valid UserRequest req) {
        if (userService.existsByUsername(req.getUsername())) {
            return Result.fail(409, "用户名已存在");
        }
        userService.create(req);
        return Result.ok(null);
    }

    @DeleteMapping("/{id}")
    public Result<Void> delete(@PathVariable Long id) {
        int rows = userService.delete(id);
        if (rows == 0) {
            throw new IllegalStateException("删除失败：用户不存在");
        }
        return Result.ok(null);
    }

    @GetMapping("/summary")
    public Result<String> summary() {
        long total = userService.count();
        return Result.ok(String.format("共 %d 名用户", total));
    }
}
