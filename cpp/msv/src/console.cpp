#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include "console.hpp"

#include <cstddef>
#include <string>
#include <windows.h>

void print_stderr(std::string_view utf8_msg)
{
    if (utf8_msg.empty())
    {
        return;
    }

    const HANDLE h_err = GetStdHandle(STD_ERROR_HANDLE);
    if (h_err == nullptr || h_err == INVALID_HANDLE_VALUE)
    {
        return;
    }

    DWORD console_mode = 0;
    if (GetConsoleMode(h_err, &console_mode) != 0)
    {
        // 目标是真实控制台窗口：转 UTF-16 后通过 WriteConsoleW 直写，不依赖也不修改宿主终端代码页
        const int utf8_len = static_cast<int>(utf8_msg.size());
        const int wlen = MultiByteToWideChar(CP_UTF8, 0, utf8_msg.data(), utf8_len, nullptr, 0);
        if (wlen > 0)
        {
            std::wstring wmsg(static_cast<std::size_t>(wlen), L'\0');
            MultiByteToWideChar(CP_UTF8, 0, utf8_msg.data(), utf8_len, wmsg.data(), wlen);

            DWORD written = 0;
            WriteConsoleW(h_err, wmsg.data(), static_cast<DWORD>(wmsg.size()), &written, nullptr);
        }
    }
    else
    {
        // 目标是管道或文件重定向：原样输出 UTF-8 字节流
        DWORD written = 0;
        WriteFile(h_err, utf8_msg.data(), static_cast<DWORD>(utf8_msg.size()), &written, nullptr);
    }
}
