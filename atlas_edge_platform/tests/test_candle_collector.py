from atlas_edge.candle_collector import parse_gate,parse_bitget,parse_mexc,parse_kucoin
NOW=1_800_000_000_000

def test_parse_gate_uses_contract_volume_and_quote_turnover():
 rows=[{'t':1799999880,'o':'10','h':'12','l':'9','c':'11','v':3,'sum':'33'}]
 out=parse_gate(rows,NOW);assert len(out)==1;assert out[0]['volume_contracts']=='3';assert out[0]['turnover_quote']=='33'

def test_parse_bitget_preserves_base_and_quote_volumes():
 out=parse_bitget([['1799999880000','10','12','9','11','2.5','27.5']],NOW)
 assert out[0]['volume_base']=='2.5' and out[0]['turnover_quote']=='27.5'

def test_parse_mexc_parallel_arrays():
 d={'time':[1799999880],'open':['10'],'high':['12'],'low':['9'],'close':['11'],'vol':[5],'amount':[55]}
 out=parse_mexc(d,NOW);assert out[0]['volume_contracts']=='5' and out[0]['turnover_quote']=='55'

def test_parse_kucoin_ohlc_order_is_open_high_low_close():
 out=parse_kucoin([[1799999880000,'10','12','9','11',5,55]],NOW)
 assert (out[0]['open'],out[0]['high'],out[0]['low'],out[0]['close'])==('10','12','9','11')