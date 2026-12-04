# sky130 HD 的轨道定义（与 OpenROAD 的 sky130hd 平台一致）
#
# initialize_floorplan 之后、place_pins / tapcell / 布线之前必须建立 track grid；
# 数值来自 sky130 HD PDK 的版图规则，单位微米。
#
# 幂等：同一个 OpenROAD 进程只建立一次。重复 make_tracks 会为同一层追加一套
# 坐标相同的轨道，place_pins 随后拿到两份重合的 slot，把不同 pin 分到同一
# 位置并报 PPL-0106/PPL-0107；这个错误离根因很远，所以在这里直接拦住。
if {[info exists ::DPM_TRACKS_CREATED]} {
    puts "==> 轨道已建立，跳过重复的 tracks.tcl"
    return
}
set ::DPM_TRACKS_CREATED 1

make_tracks li1  -x_offset 0.23 -x_pitch 0.46 -y_offset 0.17 -y_pitch 0.34
make_tracks met1 -x_offset 0.17 -x_pitch 0.34 -y_offset 0.17 -y_pitch 0.34
make_tracks met2 -x_offset 0.23 -x_pitch 0.46 -y_offset 0.23 -y_pitch 0.46
make_tracks met3 -x_offset 0.34 -x_pitch 0.68 -y_offset 0.34 -y_pitch 0.68
make_tracks met4 -x_offset 0.46 -x_pitch 0.92 -y_offset 0.46 -y_pitch 0.92
make_tracks met5 -x_offset 1.70 -x_pitch 3.40 -y_offset 1.70 -y_pitch 3.40
