#pragma once

#include <string_view>

// 向标准错误流（stderr）输出 UTF-8 文本：
// - 若目标为交互式控制台终端，转为 UTF-16 后通过 WriteConsoleW 直写，无视终端代码页避免乱码；
// - 若目标为管道或重定向文件，通过 WriteFile 原样输出标准 UTF-8 字节流。
void print_stderr(std::string_view utf8_msg);
