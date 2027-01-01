local verilator_options = {
    "--trace-fst", { "--x-assign", "unique" }, { "--x-initial", "unique" }, "-Wno-SYMRSVDWORD", "-DENABLE_INITIAL_REG_",
    "--coverage"
}
local test_args = { "+verilator+rand+reset+2", "-fc" }

target("mill.compile", function ()
    set_kind("phony")
    set_default(false)

    on_config(function (_)
        -- 保证串行执行一次编译
        local mill = path.join(os.projectdir(), "mill")
        os.vrunv(mill, { "compile" })
    end)
end)

local common_file_list = {}
for _, file in ipairs(os.files("*.cppm")) do
    local name = path.basename(file)
    table.append(common_file_list, name)
    target(name .. "Common", function ()
        set_kind("object")
        set_policy("build.c++.modules", true)
        add_packages("verilator")
        add_packages("verilator_utils", { components = "main" })
        add_packages("doctest_module", { components = "core" })
        add_files(file, { public = true })
        on_config(function (target)
            import("core.cache.detectcache")
            local verilator = target:pkg("verilator")
            if verilator then
                local root = detectcache:get2("verilator", "installdir")
                if root then
                    return root
                end
                root = verilator:installdir()
                if not root then
                    import("lib.detect.find_tool")
                    local tool = find_tool("verilator", { system = true })
                    root = tool and os.iorunv(tool.program, {"--getenv", "VERILATOR_ROOT"}):trim()
                end
                detectcache:set2("verilator", "installdir", root)
                assert(root, "找不到verilator安装路径")
                target:add("includedirs", path.join(root, "include"))
            end
        end)
    end)
end

for _, file in ipairs(os.files("*.cpp")) do
    local name = path.basename(file)

    target(name .. "Verilator", function ()
        add_deps("mill.compile")
        add_rules("mill.verilator.shared")
        add_toolchains("@verilator")
        set_warnings("none")
        set_policy("build.fence", true)
        if is_mode("debug") then
            set_optimize("fast")
        end
        add_values("mill.target", name)
        -- chisel3.ltl.AssertProperty 的 checker/bind 在 build/chisel/<Name>/verification 下；
        -- bind 文件用 `include "layers-*.sv"`，需要把 verification 目录加入 include 搜索路径
        local target_options = table.clone(verilator_options)
        local verification_dir = path.join(get_config("builddir"), "chisel", name, "verification")
        table.insert(target_options, "-I" .. verification_dir)
        table.insert(target_options, "-I" .. path.join(verification_dir, "assert"))
        add_values("verilator.flags", target_options)

        on_load(function (target)
            target:set("targetdir", path.join(target:targetdir(), name))
        end)
    end)

    target(name, function ()
        set_policy("build.c++.modules", true)
        add_packages("verilator_utils", { components = "main" })
        add_packages("doctest_module", { components = "core" })
        add_deps(name .. "Verilator")
        add_files(file)
        add_rpathdirs("$ORIGIN/../lib", { installonly = true })
        for _, common_file_name in ipairs(common_file_list) do
            if name:startswith(common_file_name) then
                add_deps(common_file_name .. "Common")
            end
        end

        on_load(function (target)
            target:set("targetdir", path.join(target:targetdir(), name))
        end)

        set_runargs(test_args)
        add_tests("rtl", { runargs = test_args })
    end)
end
