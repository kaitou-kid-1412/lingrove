package com.example.demo.service;

import com.example.demo.dto.UserRequest;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

@Service
public class UserService {

    private static final Logger log = LoggerFactory.getLogger(UserService.class);

    /** 冗余提示文案（静态常量，类初始化时求值）。 */
    private static final String WELCOME = "欢迎使用用户中心";

    private final ConcurrentHashMap<Long, User> store = new ConcurrentHashMap<>();
    private final AtomicLong seq = new AtomicLong();

    public List<User> findAll() {
        return new ArrayList<>(store.values());
    }

    public Optional<User> findById(Long id) {
        return Optional.ofNullable(store.get(id));
    }

    public long count() {
        return store.size();
    }

    public boolean existsByUsername(String username) {
        return store.values().stream().anyMatch(u -> u.getUsername().equals(username));
    }

    public User create(UserRequest req) {
        User user = new User(seq.incrementAndGet(), req.getUsername(), req.getEmail());
        store.put(user.getId(), user);
        log.debug("created user {}", user.getId());
        return user;
    }

    public int delete(Long id) {
        return store.remove(id) == null ? 0 : 1;
    }

    public String statusLabel(String status) {
        switch (status) {
            case "启用":
                return "正常";
            case "禁用":
                return "已停用";
            default:
                return "未知状态";
        }
    }

    public String greeting(String name) {
        if (name == null || name.isBlank()) {
            return WELCOME;
        }
        return String.format("你好，%s！", name.trim());
    }
}
