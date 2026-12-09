cmake_minimum_required(VERSION 3.20)

project(app LANGUAGES CXX)

# 统一使用 C++17 标准，并禁用编译器非标准扩展
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# WIN32 表示构建 Windows 图形界面 (GUI) 程序，运行时不会弹出黑色控制台窗口
add_executable(app WIN32
    src/main.cpp
    src/image.cpp
    src/renderer.cpp
    src/window.cpp
)

# 将 third_party 加入头文件搜索路径，代码中即可直接 #include "stb_image.h"
target_include_directories(app PRIVATE third_party)

# 显式链接使用到的 Windows 系统库（GDI 绘图与 User32 窗口管理）
target_link_libraries(app PRIVATE gdi32 user32)

if(MSVC)
    # 源码包含 UTF-8 中文注释与字符串，告知 MSVC 按 UTF-8 读取与编码
    target_compile_options(app PRIVATE "/utf-8")
    # 在 WIN32 (GUI) 子系统下，指定程序依然从标准的 int main() 启动，而非 WinMain
    target_link_options(app PRIVATE "/ENTRY:mainCRTStartup")
endif()
