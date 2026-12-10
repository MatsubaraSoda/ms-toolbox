#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include "console.hpp"
#include "window.hpp"

#include <cwchar>
#include <iostream> // for std::cin
#include <string>
#include <string_view>
#include <vector>
#include <windows.h>
#include <shellapi.h>

// 将 Win32 宽字符字符串转换为内部统一使用的 UTF-8 字符串
static std::string wide_to_utf8(const wchar_t* wstr)
{
    if (wstr == nullptr || wstr[0] == L'\0')
    {
        return {};
    }

    const int wlen = static_cast<int>(std::wcslen(wstr));
    const int utf8_len = WideCharToMultiByte(CP_UTF8, 0, wstr, wlen, nullptr, 0, nullptr, nullptr);
    if (utf8_len <= 0)
    {
        return {};
    }

    std::string result(static_cast<std::size_t>(utf8_len), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wstr, wlen, result.data(), utf8_len, nullptr, nullptr);
    return result;
}

// 去除字符串首尾的空白字符（空格、制表符、回车、换行）
static std::string_view trim_whitespace(std::string_view sv)
{
    constexpr std::string_view kWhitespace = " \t\r\n";

    const std::size_t first = sv.find_first_not_of(kWhitespace);
    if (first == std::string_view::npos)
    {
        return {};
    }

    const std::size_t last = sv.find_last_not_of(kWhitespace);
    return sv.substr(first, last - first + 1);
}

// 清洗 stdin 输入的单行路径文本
static std::string clean_stdin_line(std::string_view sv, bool is_first_line)
{
    // 1. 若首行开头包含 UTF-8 BOM (\xEF\xBB\xBF)，先将其剥离
    if (is_first_line && sv.size() >= 3 &&
        static_cast<unsigned char>(sv[0]) == 0xEF &&
        static_cast<unsigned char>(sv[1]) == 0xBB &&
        static_cast<unsigned char>(sv[2]) == 0xBF)
    {
        sv.remove_prefix(3);
    }

    // 2. 去除首尾空白字符
    sv = trim_whitespace(sv);

    // 3. 若首尾成对包裹了双引号 "..."（兼容 Win11“复制文件地址”格式），剥离外层双引号后再去除一次首尾空白
    if (sv.size() >= 2 && sv.front() == '"' && sv.back() == '"')
    {
        sv.remove_prefix(1);
        sv.remove_suffix(1);
        sv = trim_whitespace(sv);
    }

    return std::string(sv);
}

static void print_usage()
{
    print_stderr(
        "用法一：msv <图片路径...>\n"
        "用法二：通过管道/文件重定向传入 UTF-8 编码的图片路径列表（每行一个路径）。\n");
}

int main()
{
    int wargc = 0;
    LPWSTR* wargv = CommandLineToArgvW(GetCommandLineW(), &wargc);
    if (wargv == nullptr)
    {
        print_stderr("错误：无法解析命令行参数。\n");
        return 1;
    }

    std::vector<std::string> image_paths;

    if (wargc > 1)
    {
        // 优先使用命令行参数，忽略 stdin（CommandLineToArgvW 已处理过命令行引号，无需二次剥离）
        image_paths.reserve(static_cast<std::size_t>(wargc - 1));
        for (int i = 1; i < wargc; ++i)
        {
            image_paths.push_back(wide_to_utf8(wargv[i]));
        }
        LocalFree(wargv);
    }
    else
    {
        LocalFree(wargv);

        // 无参调用时检查标准输入句柄类型，防止用户在终端直接裸敲回车导致进程阻塞挂起
        const HANDLE h_stdin = GetStdHandle(STD_INPUT_HANDLE);
        if (h_stdin == nullptr || h_stdin == INVALID_HANDLE_VALUE)
        {
            print_usage();
            return 1;
        }

        const DWORD stdin_type = GetFileType(h_stdin);
        if (stdin_type != FILE_TYPE_PIPE && stdin_type != FILE_TYPE_DISK)
        {
            print_usage();
            return 1;
        }

        // 从管道或重定向文件按行读取 UTF-8 路径直至 EOF
        std::string line;
        bool is_first_line = true;
        while (std::getline(std::cin, line))
        {
            std::string cleaned = clean_stdin_line(line, is_first_line);
            is_first_line = false;

            if (!cleaned.empty())
            {
                image_paths.push_back(std::move(cleaned));
            }
        }
    }

    if (image_paths.empty())
    {
        print_stderr("错误：未提供有效的图片路径。\n");
        return 1;
    }

    return show_window(image_paths);
}
