# センサーCLI仕様

| センサーID | 機器 | BCM番号 |
| --- | --- | --- |
| `ads1115` | 曲げセンサー2本、RPR-220 | SDA GPIO2、SCL GPIO3 |
| `ds18b20` | 防水温度センサー | DATA GPIO4 |
| `uart` | DFRobot SEN0598水中超音波センサー | Pi側TX GPIO14、RX GPIO15 |
| `hx711_10kg` | 10 kgロードセル | DT GPIO13、SCK GPIO19（BSS138のLV側） |
| `hx711_5kg` | 5 kgロードセル | DT GPIO5、SCK GPIO6（BSS138のLV側） |
| `hc_sr04` | 超音波センサー | TRIG GPIO23、ECHO GPIO24（レベル変換後） |
| `am2302` | 温湿度センサー | DATA GPIO17 |

HX711の割り当ては配線担当者が定めた5 kg用GPIO5/6、10 kg用GPIO13/19をv0.3.2から採用しています。CLIが返す`counts`は校正前のAD変換値です。

`yukimiru pins`でBCM番号とヘッダーの物理番号を確認できます。ADS1115の既定はアドレス`0x48`、曲げセンサーはA0とA1、RPR-220はA2です。`--ads-address`、`--ads-channels`、`--ds-id`で対応する機器を選べます。

SEN0598は既定で`/dev/serial0`、115200 baud、8N1を使い、`0x55`の要求に対する距離応答を読みます。メーカー仕様のチェックサムと20–3000 mmの範囲を確認します。水中での実機応答は接続後に確認してください。[DFRobotの通信仕様](https://wiki.dfrobot.com/sen0598/docs/18120)

`yukimiru read --json`はローカルの標準出力に結果を返します。異常があっても残りのセンサーの読み取りを継続します。終了コードは成功が0、センサー異常が1、設定エラーが2です。

仮想配線の検証、デモ用応答、ブラウザー操作は[rpi-emulator](https://github.com/dcon2027-yukidaruma/rpi-emulator)を利用してください。
