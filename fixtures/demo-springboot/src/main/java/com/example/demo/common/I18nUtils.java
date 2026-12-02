package com.example.demo.common;

import java.util.Locale;
import org.springframework.context.MessageSource;
import org.springframework.context.i18n.LocaleContextHolder;
import org.springframework.stereotype.Component;

/**
 * Static facade over Spring's MessageSource so business code can call
 * {@code I18nUtils.getMessage("key", args)} from anywhere.
 */
@Component
public final class I18nUtils {

    private static MessageSource messageSource;

    private I18nUtils() {}

    @org.springframework.beans.factory.annotation.Autowired
    public void setMessageSource(MessageSource source) {
        messageSource = source;
    }

    public static String getMessage(String key, Object... args) {
        return getMessage(key, LocaleContextHolder.getLocale(), args);
    }

    public static String getMessage(String key, Locale locale, Object... args) {
        if (messageSource == null) {
            return key;
        }
        return messageSource.getMessage(key, args, key, locale);
    }
}
