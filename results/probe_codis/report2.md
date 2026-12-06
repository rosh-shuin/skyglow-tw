--- date_key_map @ 24100
        setValuesToNull(obj[key]);
        }
    }
}

function getDaysInMonthFromDate(dateString) {
    const date = new Date(dateString);

    const year = date.getFullYear();
    const month = date.getMonth(); // æ³¨æï¼æä»½æ¯å¾ 0 éå§ç

    return new Date(year, month + 1, 0).getDate();
}

function stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) => '"' + a.join("") + '"')

        // console.log(header)
        re
--- date_key_map @ 38924
            let menu_type = input_type
                let time_config = time_map[menu_type]
                let vtable = $.extend(
                    {},
                    JSON.parse(JSON.stringify(global.config.vtable.table_data)),
                    {
                        date_length: time_config.date_length,
                        name: menu_type,
                        vue_date_key: date_key_map[menu_type],
                        //        title: 'æ¥å ±è¡¨ (daily data)',
                        sorting: false,
                        fixed_header: true,
                        fixed_column: true,
                        autoload: false,
                        page_size: false,
                        remove_empty_columns: [undefined, "", "--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date = global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end
--- date_key_map @ 39604
     page_size: false,
                        remove_empty_columns: [undefined, "", "--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date = global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end: range.end,
                            }
                        },
                        thead_rows: time_config.thead_rows,
                        thead_columns: time_config.thead_columns,
                        list_data: time_config.list_data,
                        tbody_rows: [],
                    }
                )
                return vtable
            },
            get_csv_header(remove_columns) {
                let skip = { 0: 1 }
                if (time_type === "month") {
                    skip[1] = [0]
                    skip[2] = 1
                } else if (time_type === "year") {
                    skip[1] = [0, 1, 2, 3, 8]
            
--- filters: function @ 39444
ing: false,
                        fixed_header: true,
                        fixed_column: true,
                        autoload: false,
                        page_size: false,
                        remove_empty_columns: [undefined, "", "--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date = global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end: range.end,
                            }
                        },
                        thead_rows: time_config.thead_rows,
                        thead_columns: time_config.thead_columns,
                        list_data: time_config.list_data,
                        tbody_rows: [],
                    }
                )
                return vtable
            },
            get_csv_header(remove_columns) {
                let skip = { 0: 1 }
                if (time_type === "month") {
                    
--- filters: function @ 63566
ing: false,
                        fixed_header: true,
                        fixed_column: true,
                        autoload: false,
                        page_size: false,
                        remove_empty_columns: [undefined, "", "--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date =
                                global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end: range.end,
                            }
                        },
                        thead_rows: time_config.thead_rows,
                        thead_columns: time_config.thead_columns,
                        list_data: time_config.list_data,
                        tbody_rows: [],
                    }
                )
                return vtable
            },
            get_csv_header(remove_columns) {
                let skip = { 0: 1 }
                if (time_type ===
--- filters: function @ 123531
ting: false,
                        fixed_header: true,
                        fixed_column: true,
                        autoload: false,
                        page_size: false,
                        remove_empty_columns: remove_empty_columns,
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            if (global.vm.$refs["stn-tool"].stn_info.is_height_ge762) {
                                $(".SeaPresUnit").html("éåä½é«åº¦<br>(gpm)")
                                $(".SeaPresEn").text("Geopotential Height")
                            } else {
                                $(".SeaPresUnit").html("æµ·å¹³é¢æ°£å£<br>(hPa)")
                                $(".SeaPresEn").text("SeaPres")
                            }

                            time_type = menu_type
                            let date = global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end: range.end,
                                item: global.vm.$refs['stn-tool'
--- get_range @ 39689
"--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date = global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end: range.end,
                            }
                        },
                        thead_rows: time_config.thead_rows,
                        thead_columns: time_config.thead_columns,
                        list_data: time_config.list_data,
                        tbody_rows: [],
                    }
                )
                return vtable
            },
            get_csv_header(remove_columns) {
                let skip = { 0: 1 }
                if (time_type === "month") {
                    skip[1] = [0]
                    skip[2] = 1
                } else if (time_type === "year") {
                    skip[1] = [0, 1, 2, 3, 8]
                    skip[2] = 1
                }
                return get_csv_header(remove
--- get_range @ 41159
                   skip[1] = [0, 1, 2, 3, 8]
                    skip[2] = 1
                }
                return get_csv_header(remove_columns, skip)
            },
            get_data(json) {
                if (json.dts !== void 0) {
                    return json.dts
                }
                return json.data && json.data.length ? json.data[0].dts : []
            },
            get_range(date) {
                let start = moment(date).format("YYYY-MM-DD")
                let end = ""

                if (time_type === "date") {
                    end = moment(date).format("YYYY-MM-DD")
                } else if (time_type === "month") {
                    start = moment(date).format("YYYY-MM")
                    end = start
                } else if (time_type === "year") {
                    start = moment(date).format("YYYY")
                    end = start
                }
                return { start, end }
            },
            get_time(o) {
                let t = o.datatime !== void 0 ? o.datatime : o.dtime
                return +new Date(t)
            },
            get_display_time(t) {
                return moment(t).format("YYYY/MM/DD HH:mm")
            },
            d1: {
                chart_text: "æ½®ä½",
                table_text: "æ½®ä½",
                unit: "m",
                min(value) {
                    return value.min
                },
                max(value) {
                    return value.max
                },
                value(o) {
                    // https://www.convertworld.com/zh-hant/length/mi
--- get_range @ 63843
ctions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date =
                                global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
                                date: date,
                                type: menu_type,
                                stn_ID: global.vm.$refs["stn-tool"].stn_info.ID,
                                stn_type: stn_type,
                                more: global.vm.$refs["stn-tool"].stn_info.more,
                                start: range.start,
                                end: range.end,
                            }
                        },
                        thead_rows: time_config.thead_rows,
                        thead_columns: time_config.thead_columns,
                        list_data: time_config.list_data,
                        tbody_rows: [],
                    }
                )
                return vtable
            },
            get_csv_header(remove_columns) {
                let skip = { 0: 1 }
                if (time_type === "month") {
                    skip[1] = [0, 5, 6, 10]
                } else if (time_type === "year") {
                    skip[1] = [0, 1, 6, 7, 12, 16]
                }
                return get_csv_header(remove_columns, skip)
            },
            get_da
--- stn_type @ 24035
bj[key] = '--';

        if (typeof obj[key] === 'object') {
            setValuesToNull(obj[key]);
        }
    }
}

function getDaysInMonthFromDate(dateString) {
    const date = new Date(dateString);

    const year = date.getFullYear();
    const month = date.getMonth(); // æ³¨æï¼æä»½æ¯å¾ 0 éå§ç

    return new Date(year, month + 1, 0).getDate();
}

function stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) 
--- stn_type @ 24401
}

function stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) => '"' + a.join("") + '"')

        // console.log(header)
        return header
    }

    let config = {
        Tide_st: {
            disable_menu: ["chart_month", 'one_date', 'one_month', 'one_year'],
            get_vtable(input_type) {
                let time_map = {
                    report_date: {
                        date_length: 10,
              
--- stn_type @ 24413
stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) => '"' + a.join("") + '"')

        // console.log(header)
        return header
    }

    let config = {
        Tide_st: {
            disable_menu: ["chart_month", 'one_date', 'one_month', 'one_year'],
            get_vtable(input_type) {
                let time_map = {
                    report_date: {
                        date_length: 10,
                        th
--- report_month @ 24164
etDaysInMonthFromDate(dateString) {
    const date = new Date(dateString);

    const year = date.getFullYear();
    const month = date.getMonth(); // æ³¨æï¼æä»½æ¯å¾ 0 éå§ç

    return new Date(year, month + 1, 0).getDate();
}

function stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) => '"' + a.join("") + '"')

        // console.log(header)
        return header
    }

    let config = {
        Tide_st: {
       
--- report_month @ 24180
mDate(dateString) {
    const date = new Date(dateString);

    const year = date.getFullYear();
    const month = date.getMonth(); // æ³¨æï¼æä»½æ¯å¾ 0 éå§ç

    return new Date(year, month + 1, 0).getDate();
}

function stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) => '"' + a.join("") + '"')

        // console.log(header)
        return header
    }

    let config = {
        Tide_st: {
            disable_men
--- report_month @ 24254
 = date.getFullYear();
    const month = date.getMonth(); // æ³¨æï¼æä»½æ¯å¾ 0 éå§ç

    return new Date(year, month + 1, 0).getDate();
}

function stn_config(menu_type, stn_type) {
    let time_type = menu_type.split("_")[1]

    let date_key_map = {
        'report_date': 'report_date',
        'report_month': 'report_month',
        'report_year': 'report_year',
        'one_date': 'report_month',
        'one_month': 'report_year',
        'one_year': 'report_year',
    }

    let config_type = ["Tide_st", "Wave_st"].includes(stn_type) ? stn_type : "default"

    function get_csv_header(remove_columns, skip) {
        skip = skip || {}
        let thead_rows = config[config_type].get_vtable(menu_type).thead_rows
        let cols = []
        for (let ri = 0; ri < thead_rows.length; ri++) {
            if (skip[ri] && skip[ri] == 1) {
                continue
            }
            let row = thead_rows[ri]
            for (let ci = 0; ci < row.length; ci++) {
                if (skip[ri] && skip[ri].includes(ci)) {
                    continue
                }
                col = row[ci]
                cols[ci] = cols[ci] || []
                cols[ci][ri] = lib.html_decode(col)
            }
        }

        let header = cols
            .filter((o, i) => {
                return !remove_columns.includes(i)
            })
            .map((a) => '"' + a.join("") + '"')

        // console.log(header)
        return header
    }

    let config = {
        Tide_st: {
            disable_menu: ["chart_month", 'one_date', 'one_month', 'one_year'],
            get_v
--- menu_type = @ 38540
l([row, "tide_LLWLT_LLWL", "heighttide_value"], "DontChange"),
                                        tide_MR: SpecialVal([row, "tide_MR"], "DontChange"),
                                    })
                                })
                            }
                            return { data: result }
                        },
                    },
                }
                let menu_type = input_type
                let time_config = time_map[menu_type]
                let vtable = $.extend(
                    {},
                    JSON.parse(JSON.stringify(global.config.vtable.table_data)),
                    {
                        date_length: time_config.date_length,
                        name: menu_type,
                        vue_date_key: date_key_map[menu_type],
                        //        title: 'æ¥å ±è¡¨ (daily data)',
                        sorting: false,
                        fixed_header: true,
                        fixed_column: true,
                        autoload: false,
                        page_size: false,
                        remove_empty_columns: [undefined, "", "--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date = global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
                            return {
         
--- menu_type = @ 62662
,
                                        wind_P_6: SpecialVal([row, "wind_P_6"],"DontChange"),
                                        wind_P_7: wind_lv7,
                                    })
                                })
                            }
                            return { data: result }
                        },
                    },
                }
                let menu_type = input_type
                let time_config = time_map[menu_type]
                let vtable = $.extend(
                    {},
                    JSON.parse(JSON.stringify(global.config.vtable.table_data)),
                    {
                        date_length: time_config.date_length,
                        name: menu_type,
                        vue_date_key: date_key_map[menu_type],
                        //        title: 'æ¥å ±è¡¨ (daily data)',
                        sorting: false,
                        fixed_header: true,
                        fixed_column: true,
                        autoload: false,
                        page_size: false,
                        remove_empty_columns: [undefined, "", "--"],
                        actions: {
                            list_api: { url: "api/station" },
                        },
                        filters: function () {
                            time_type = menu_type.split("_")[1]
                            let date =
                                global.vm.$refs["stn-tool"].table[date_key_map[menu_type]]
                            let range = config[config_type].get_range(date)
              
--- menu_type = @ 67529
n;
                    SunShineMonth = SunShineDuration;
                    SunShineYear = SunShineDuration;
                }
                // SunShineDuration ç¬¬äºè¡
                let SunShineDurationTitle = 'Sunshine'
                if (global.vm.$refs['stn-tool']?.stn_info?.type === 'agr') {
                    SunShineDurationTitle = 'GloblDur'
                }

                let menu_type = input_type
                let time_map = {
                    report_date: {
                        filename_postfix: '',
                        date_length: 10,
                        thead_rows: [
                            [
                                " ",
                                "Press",
                                "Press",
                                "Temperature",
                                "dew point",
                                "RH",
                                "WD/WS",
                                "WD/WS",
                                "WD/WS",
                                "WD/WS",
                                "Precp",
                                "Precp",
                                "SunShine",
                                "SunShine",
                                "Visibility",
                                "Visibility",
                                "UVI",
                                "Cloud",
                                "Cloud",
                                "Soil",
                                "Soil",
                                "Soil",
                                "Soil",
         
attributes: [["cwb", 41], ["agr", 213], ["auto", 1014]]
cwb: {"stationID": "466910", "stationName": "鞍部", "altitude": 837.6, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
cwb: {"stationID": "466930", "stationName": "竹子湖", "altitude": 607.1, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
cwb: {"stationID": "467530", "stationName": "阿里山", "altitude": 2413.4, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
agr: {"stationID": "82H320", "stationName": "茶改中部分場", "altitude": 850, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
agr: {"stationID": "C2E990", "stationName": "新坪頂", "altitude": 549, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
agr: {"stationID": "C2H950", "stationName": "中寮", "altitude": 192, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
agr: {"stationID": "K2E710", "stationName": "苗改生物防治研究中心", "altitude": 286, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
auto: {"stationID": "C0H9A0", "stationName": "神木村", "altitude": 1595, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
auto: {"stationID": "C0I380", "stationName": "集集", "altitude": 258, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
auto: {"stationID": "C0UA30", "stationName": "白嶺", "altitude": 1397, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
auto: {"stationID": "C0UB90", "stationName": "太平山莊", "altitude": 1925, "stationAttribute": null, "obsFrequency": null, "dataStartDate": null, "dataEndDate": null, "flag": null, "obs_station_flag": null, "chargeIns": null}
