# センサー CLI 仕様

## ピン割り当て

| センサー ID | 機器 | BCM 番号 |
| --- | --- | --- |
| `ads1115` | 曲げセンサ2本、RPR-220 | SDA GPIO2、SCL GPIO3 |
| `ds18b20` | 防水温度センサ | DATA GPIO4 |
| `uart` | 水中 IP68 超音波センサ | Pi 側 TX GPIO14、RX GPIO15 |
| `hx711_10kg` | 10 kg ロードセル | DT GPIO5、SCK GPIO6 |
| `hx711_5kg` | 5 kg ロードセル | DT GPIO13、SCK GPIO19 |
| `hc_sr04` | 超音波センサ | TRIG GPIO23、ECHO GPIO24（レベル変換後） |
| `am2302` | 温湿度センサ | DATA GPIO17 |

`yukimiru pins` は BCM 番号と40ピンヘッダー上の物理番号を表示します。実機では共通 GND を取り、HC-SR04 の ECHO はレベル変換を通して GPIO24 に入れます。UART の接続とボーレートはセンサの型番と仕様で確認します。

## シナリオの形式

`sensors` 内の各センサーに、信号線の BCM 番号を `pins`、応答値を `sample` として指定します。`pins` のキーは `yukimiru example` が出力する名称を使います。UART の `tx`、`rx` は Pi 側の信号名です。

```json
{
  "sensors": {
    "uart": {
      "pins": { "tx": 14, "rx": 15 },
      "sample": "01 23 45 67"
    }
  }
}
```

上記のように一部だけを記述したケースは、`yukimiru simulate --scenario scenario.json --sensor uart` で単独試験できます。全体を選ぶと、記述していないセンサーは未接続として報告されます。

| センサー | `sample` の形式 | 表示 |
| --- | --- | --- |
| ADS1115 | 曲げ1・曲げ2・RPR-220 の符号付き16ビット値の配列 | カウントと電圧。ゲイン1、既定入力 A0/A1/A2 |
| DS18B20 | `w1_slave` 相当の2行の文字列 | CRC が `YES` のとき温度 |
| IP68 UART | 16進バイト列 | 受信バイト。既定は `/dev/serial0` と9600 baud |
| HX711 | 符号変換前の24ビット整数 | チャネル A・ゲイン128の生カウント |
| HC-SR04 | ECHO のパルス幅（ns） | 343 m/s を使った距離換算 |
| AM2302 | 温度 °C・相対湿度 % の配列 | 温度と湿度 |

未記載または `null` の信号線は `disconnected`、誤った BCM 番号や重複接続は `wiring_error`、`sample: null` や破損した応答は `read_error` です。異常があっても残りの選択センサーを読みます。

このエミュレーターは配線ルールと読み取り・変換ロジックの開発用です。電圧、信号波形、GPIO のタイミング、実機の誤差は、センサー接続後の測定で確認します。ロードセルの重量換算には校正値、IP68 センサーの距離換算には通信仕様が必要です。

製品側は Pi 上のコマンドとして実行し、標準出力へ結果を返します。試験結果を保存する場合は `--json > reading.json` でローカルファイルに出力できます。
