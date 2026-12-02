package com.example.demo;

import static org.junit.jupiter.api.Assertions.assertEquals;

import com.example.demo.service.UserService;
import org.junit.jupiter.api.Test;

class UserServiceTest {

    @Test
    void statusLabelMapsKnownStatuses() {
        UserService service = new UserService();
        assertEquals("正常", service.statusLabel("启用"));  // 负样本：测试断言
    }
}
