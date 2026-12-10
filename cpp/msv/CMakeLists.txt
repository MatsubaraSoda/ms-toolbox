cmake_minimum_required(VERSION 3.20)

project(msv LANGUAGES CXX)

# 统一使用 C++17 标准，并禁用编译器非标准扩展
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# 默认使用 CONSOLE 控制台子系统，使终端启动程序时同步等待并正常传递 stdin、stderr 与进程退出码
add_executable(msv
    src/main.cpp
    src/console.cpp
    src/image.cpp
    src/renderer.cpp
    src/window.cpp
)

# 将 third_party 加入头文件搜索路径，代码中即可直接 #include "stb_image.h"
target_include_directories(msv PRIVATE third_party)

# 显式链接使用到的 Windows 系统库（GDI 绘图、User32 窗口管理、Shell32 命令行宽字符解析）
target_link_libraries(msv PRIVATE gdi32 user32 shell32)

if(MSVC)
    # 源码包含 UTF-8 中文注释与字符串，告知 MSVC 按 UTF-8 读取与编码
    target_compile_options(msv PRIVATE "/utf-8")
endif()

# 全局部署安装规则（例如：cmake --install build --config Release --prefix "%USERPROFILE%\.local"）
install(TARGETS msv RUNTIME DESTINATION bin)
