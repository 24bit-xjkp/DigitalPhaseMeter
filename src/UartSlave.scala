package DigitalPhaseMeter

import chisel3.*
import chisel3.ltl.AssertProperty
import chisel3.ltl.Sequence.BoolSequence
import chisel3.util.*

class UartSlavePorts extends Bundle:
    val rx = Input(Bool())
    val tx = Output(Bool())

// 控制帧格式：低4位地址（4字节对齐，省略末尾2位），高4位strb；strb为0表示读取，非0表示写入
// 写入帧格式：连续接受4字节数据，小端序
// 读取帧格式：连续发送4字节数据，小端序
class UartSlave(val baudRate: Double, val mantissaWidth: Int = 4)(using val cfg: Config) extends Module:
    private val addrWidth = 6
    private val dataWidth = 32
    override def desiredName: String = s"UartSlaveA${addrWidth}D${dataWidth}M${mantissaWidth}O${cfg.uartOverSample}"
    private val strbWidth = dataWidth / 8
    val io = IO(new Bundle:
        val uart = UartSlavePorts()
        val wr = EnqIO(AxiLiteWritePayload(addrWidth, dataWidth))
        val rd = EnqIO(AxiLiteReadPayload(addrWidth))
        val rdData = Input(UInt(dataWidth.W)))

    private val rx = Module(UartRx(baudRate, mantissaWidth))
    rx.io.sig := io.uart.rx
    private val rxData = rx.io.data
    private val rxFire = rxData.fire
    private val tx = Module(UartTx(baudRate, mantissaWidth))
    io.uart.tx := tx.io.sig
    private val txData = tx.io.data
    private val wrFire = io.wr.fire
    private val rdFire = io.rd.fire
    private val addr = Reg(UInt((addrWidth - 2).W))
    private val strb = Reg(UInt(strbWidth.W))
    private val data = Reg(UInt(dataWidth.W))

    private object StateEnum extends ChiselEnum { val sIdle, sWr, sRd, sTx = Value }
    import StateEnum.*
    private val state = RegInit(sIdle)
    private val isReadCommand = rxData.bits.head(4) === 0.U
    private val txEnd = Wire(Bool())
    switch(state):
        is(sIdle) { when(rxFire) { state := Mux(isReadCommand, sRd, sWr) } }
        is(sWr) { when(wrFire) { state := sIdle } }
        is(sRd) { when(rdFire) { state := sTx } }
        is(sTx) { when(txEnd) { state := sIdle } }

    private val isIdle = dontTouch(state === sIdle)
    private val commandReceived = isIdle && rxFire
    when(commandReceived):
        addr := rxData.bits.take(4)
        strb := rxData.bits.head(4)
    private val byteCntEnable = WireDefault(false.B)
    private val byteCounter = Counter(0 until 4, byteCntEnable, isIdle)
    private val (byteCnt, byteCntOverflow) = byteCounter
    byteCnt.suggestName("byteCnt")
    byteCntOverflow.suggestName("byteCntOverflow")

    private val isWr = state === sWr
    private val wrValid = RegInit(false.B)
    private val receiveData = isWr && rxFire
    when(receiveData):
        byteCntEnable := true.B
        data := Cat(rxData.bits, data.head(dataWidth - 8))
    when(isWr && byteCntOverflow) { wrValid := true.B }.elsewhen(wrFire) { wrValid := false.B }
    io.wr.bits.addr := Cat(addr, 0.U(2.W))
    io.wr.bits.data := data
    io.wr.bits.strb := strb
    io.wr.valid := wrValid

    private val rxReady = !state.isOneOf(sRd, sTx)
    rxData.ready := rxReady
    private val rdValid = RegInit(false.B)
    when(commandReceived && isReadCommand) { rdValid := true.B }.elsewhen(rdFire) { rdValid := false.B }
    io.rd.bits.addr := Cat(addr, 0.U(2.W))
    io.rd.valid := rdValid
    private val isRd = state === sRd
    when(isRd && rdFire) { data := io.rdData }
    private val isTx = state === sTx
    private val sendData = isTx && txData.fire
    when(sendData):
        byteCntEnable := true.B
        data := data >> 8.U
    txEnd := byteCntOverflow
    private val txValid = isTx
    txData.valid := txValid
    txData.bits := data.take(8)

    // 命令只在对应状态里有效：读命令由控制帧的握手事件触发，不能在空闲态因为
    // rxData.bits 残留的上一帧控制字节被反复置起（曾在实测中把 rd_valid 永久拉高）。
    AssertProperty(rdValid |-> isRd, label = Some("read command only in the read state"))
    AssertProperty(wrValid |-> isWr, label = Some("write command only in the write state"))
    // 下游未 ready 时命令必须保持到握手，不能丢命令。
    AssertProperty(rdValid && !rdFire |=> rdValid, label = Some("read command must hold until accepted"))
    AssertProperty(wrValid && !wrFire |=> wrValid, label = Some("write command must hold until accepted"))
    // 接收到的字节只能当作空闲态的控制帧或写状态的数据字节；读命令与响应期间不能吞掉新字节。
    AssertProperty(
        rxFire |-> (isIdle || isWr),
        label = Some("bytes are consumed only as control frame or write data")
    )
    // 第 4 个数据字节握手后的下一拍必须给出写命令。
    AssertProperty(
        isWr && rxFire && byteCnt === 3.U |=> wrValid,
        label = Some("write command follows the fourth data byte")
    )
    // 读握手后进入发送态；4 个字节全部被 UartTx 接收（txEnd）之前不能提前结束响应。
    AssertProperty(isRd && rdFire |=> isTx, label = Some("read handshake must start the response"))
    AssertProperty(isTx && !txEnd |=> isTx, label = Some("response must not end before four bytes"))

object EmitUartSlave extends Main:
    protected def emit: Unit = emitSystemVerilog(UartSlave(115200))
