# Data-source probe for the short-range model

## Himawari-9 L2 clouds, 2026-12-05 12:00 UTC

- AHI-L2-FLDK-Clouds/2026/12/05/1200/AHI-CHGT_v1r1_h09_s202612051200207_e202612051209401_c202612051214187.nc (766 MB)
- AHI-L2-FLDK-Clouds/2026/12/05/1200/AHI-CMSK_v1r1_h09_s202612051200207_e202612051209401_c202612051214187.nc (346 MB)
- AHI-L2-FLDK-Clouds/2026/12/05/1200/AHI-CPHS_v1r1_h09_s202612051200207_e202612051209401_c202612051214187.nc (85 MB)

### AHI-CHGT: 55 datasets; metadata read 227.5 MB in 217 requests, 29.1 s
- `AchaMode` () int32 chunks=None comp=None attrs={'long_name': b'Acha Mode', '_FillValue': [-999], 'units': b'1'}
- `AttemptFailRetrPct` () float32 chunks=None comp=None attrs={'long_name': b'Retrieval attempted and failed', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `CldHgtFlag` (5500, 5500, 5) int8 chunks=(200, 200, 5) comp=gzip attrs={'long_name': b'Cloud Height Parameter Quality Indicator', '_FillValue': [-128], 'valid_range': [0, 3], 'units': b'1'}
- `CldHgtFlgCnst` (5,) >f4 chunks=None comp=None attrs={}
- `CldOptDpth` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Optical Depth', '_FillValue': [-999.0], 'valid_range': [0.0, 20.0], 'units': b'1'}
- `CldOptDpthAWIPS` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Optical Depth', '_FillValue': [-999.0], 'valid_range': [0.0, 20.0], 'units': b'1'}
- `CldTopEmss` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Emissivity', '_FillValue': [-999.0], 'valid_range': [0.0, 1.0], 'units': b'1'}
- `CldTopHght` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Height', '_FillValue': [-999.0], 'valid_range': [-300.0, 20000.0], 'units': b'Meter'}
- `CldTopHghtAWIPS` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Height', '_FillValue': [-999.0], 'valid_range': [-300.0, 20000.0], 'units': b'Meter'}
- `CldTopPres` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Pressure', '_FillValue': [-999.0], 'valid_range': [0.0, 1100.0], 'units': b'hPa'}
- `CldTopPresAWIPS` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Pressure', '_FillValue': [-999.0], 'valid_range': [0.0, 1100.0], 'units': b'hPa'}
- `CldTopPresLow` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Pressure Low', '_FillValue': [-999.0], 'valid_range': [0.0, 1100.0], 'units': b'hPa'}
- `CldTopTemp` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Temperature', '_FillValue': [-999.0], 'valid_range': [180.0, 340.0], 'units': b'Kelvin'}
- `CldTopTempAWIPS` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Temperature', '_FillValue': [-999.0], 'valid_range': [180.0, 340.0], 'units': b'Kelvin'}
- `CldTopTempLow` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Temperature Low', '_FillValue': [-999.0], 'valid_range': [180.0, 340.0], 'units': b'Kelvin'}
- `CloudHgtQF` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Height Quality Flag', '_FillValue': [-128], 'valid_range': [0, 4], 'units': b'1'}
- `CloudHgtQFAWIPS` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Height Quality Flag', '_FillValue': [-128], 'valid_range': [0, 3], 'units': b'1'}
- `Columns` (5500,) >f4 chunks=None comp=None attrs={}
- `Cost` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cost', '_FillValue': [-999.0], 'valid_range': [0.0, 1000.0], 'units': b'1'}
- `DayTimePixPct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of daytime pixels', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `InverFlag` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Inversion Flag', '_FillValue': [-128], 'valid_range': [0, 1], 'units': b'1'}
- `Latitude` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Latitude', '_FillValue': [-999.0], 'units': b'degrees_north', 'valid_range': [-90.0, 90.0]}
- `Latitude_Pc` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Parallax corrected Latitude', '_FillValue': [-999.0], 'units': b'Degree'}
- `Longitude` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Longitude', '_FillValue': [-999.0], 'units': b'degrees_east', 'valid_range': [-180.0, 180.0]}
- `Longitude_Pc` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Parallax_corrected_Longitude', '_FillValue': [-999.0], 'units': b'Degree'}
- `MarginalRetrPct` () float32 chunks=None comp=None attrs={'long_name': b'Marginally successful retrieval', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `MaxCldTopHeight` () float32 chunks=None comp=None attrs={'long_name': b'Maximum of cloud top Height', '_FillValue': [-999.0], 'units': b'Meter'}
- `MaxCldTopPres` () float32 chunks=None comp=None attrs={'long_name': b'Maximum of cloud top pressure', '_FillValue': [-999.0], 'units': b'hPa'}
- `MaxCldTopTemp` () float32 chunks=None comp=None attrs={'long_name': b'Maximum of cloud top temperature', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MeanCldTopHeight` () float32 chunks=None comp=None attrs={'long_name': b'Mean of cloud top Height', '_FillValue': [-999.0], 'units': b'Meter'}
- `MeanCldTopPres` () float32 chunks=None comp=None attrs={'long_name': b'Mean of cloud top pressure', '_FillValue': [-999.0], 'units': b'hPa'}
- `MeanCldTopTemp` () float32 chunks=None comp=None attrs={'long_name': b'Mean of cloud top temperature', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MinCldTopHeight` () float32 chunks=None comp=None attrs={'long_name': b'Minimum of cloud top Height', '_FillValue': [-999.0], 'units': b'Meter'}
- `MinCldTopPres` () float32 chunks=None comp=None attrs={'long_name': b'Minimum of cloud top pressure', '_FillValue': [-999.0], 'units': b'hPa'}
- `MinCldTopTemp` () float32 chunks=None comp=None attrs={'long_name': b'Minimum of cloud top temperature', '_FillValue': [340.0], 'units': b'Kelvin'}
- `NightTimePixPct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of nighttime pixels', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `NoRetrAttemptPct` () float32 chunks=None comp=None attrs={'long_name': b'No retrieval attempted', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `NumOfQualityFlag` () int8 chunks=None comp=None attrs={'long_name': b'Number of quality flag', '_FillValue': [-128], 'units': b'1'}
- `PcError` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Pressure Error', '_FillValue': [-999.0], 'valid_range': [0.0, 1000.0], 'units': b'hPa'}
- `ProcOrder` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Processing_Order', '_FillValue': [-128], 'valid_range': [0, 4], 'units': b'1'}
- `Rows` (5500,) >f4 chunks=None comp=None attrs={}
- `Shadow_Mask` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Shadow Mask', '_FillValue': [-128], 'valid_range': [0, 1], 'units': b'1'}
- `StartColumn` () int32 chunks=None comp=None attrs={'long_name': b'Start column index', 'units': b'1'}
- `StartRow` () int32 chunks=None comp=None attrs={'long_name': b'Start row index', 'units': b'1'}
- `StdDevCldTopHeight` () float32 chunks=None comp=None attrs={'long_name': b'Std Dev of cloud top Height', '_FillValue': [-999.0], 'units': b'Meter'}
- `StdDevCldTopPres` () float32 chunks=None comp=None attrs={'long_name': b'Std Dev of cloud top pressure', '_FillValue': [-999.0], 'units': b'hPa'}
- `StdDevCldTopTemp` () float32 chunks=None comp=None attrs={'long_name': b'Std Dev of cloud top temperature', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `TcError` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Temperature Error', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'Kelvin'}
- `TerminatorPixPct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of terminator pixels', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `TotalCloudPixel` () int32 chunks=None comp=None attrs={'long_name': b'Total Number of detected cloud pixels', '_FillValue': [-999], 'units': b'1'}
- `ValidRetrPct` () float32 chunks=None comp=None attrs={'long_name': b'Fully successful retrieval', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `ZcError` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Top Height Error', '_FillValue': [-999.0], 'valid_range': [0.0, 10000.0], 'units': b'Meter'}
- `granule_level_quality_flag` () int64 chunks=None comp=None attrs={'long_name': b'Cloud Height Granule Level Degradation Quality Flag', 'flag_meanings': b'Missing_Channel_Degradation Missing_Ancillary_SST_Degradation Complete_IR_Failure', 'units': b'1', '_FillValue': [-999], 'valid_range': [0, 63]}
- `x` (5500,) >f4 chunks=None comp=None attrs={}
- `y` (5500,) >f4 chunks=None comp=None attrs={}

### AHI-CMSK: 42 datasets; metadata read 108.2 MB in 104 requests, 14.3 s
- `CldMaskPkedCnst` (7,) >f4 chunks=None comp=None attrs={}
- `Clear` () float32 chunks=None comp=None attrs={'long_name': b'Percent of Pixels that passed no test for cloud and failed a test for spatial heterogeneity', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `ClearProbClear` () float32 chunks=None comp=None attrs={'long_name': b'Percent of Clear and Probably Clear', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `CloudMask` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Mask', '_FillValue': [-128], 'valid_range': [0, 3], 'units': b'1', 'flag_values': [0, 1, 2, 3], 'flag_meanings': b'clear probably_clear probably_cloudy cloudy'}
- `CloudMaskBinary` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Mask Binary', '_FillValue': [-128], 'valid_range': [0, 1], 'units': b'1'}
- `CloudMaskBinaryAWIPS` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Mask Binary', '_FillValue': [-128], 'valid_range': [0, 1], 'units': b'1'}
- `CloudMaskPacked` (5500, 5500, 7) int8 chunks=(200, 200, 7) comp=gzip attrs={'long_name': b'Diagnostic Cloud Mask', '_FillValue': [-128], 'valid_range': [-128, 127], 'units': b'1'}
- `CloudMaskPackedConstant` () int32 chunks=None comp=None attrs={'long_name': b'Cloud Mask Packed Constant', '_FillValue': [-999], 'units': b'1'}
- `CloudMaskQualFlag` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Mask Quality Flag', '_FillValue': [-128], 'valid_range': [0, 6], 'units': b'1'}
- `CloudMaskQualFlagAWIPS` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Mask Quality Flag', '_FillValue': [-128], 'valid_range': [0, 6], 'units': b'1'}
- `CloudProbability` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Probability', '_FillValue': [-999.0], 'valid_range': [0.0, 1.0], 'units': b'1'}
- `Cloudy` () float32 chunks=None comp=None attrs={'long_name': b'Percent of Pixels that passed a test for cloud and failed a test for cloud edge', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `ClrSkyOBS_RTM` (5, 5500, 5500) float32 chunks=(5, 200, 200) comp=gzip attrs={'long_name': b'RTM observation - RTM for Clear Sky IR Channels 07,RTM observation - RTM for Clear Sky IR Channels 09,RTM observation - RTM for Clear Sky IR Channels 11,RTM observation - RTM for Clear Sky IR Channels 14,RTM observation - RTM for Clear Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `Columns` (5500,) >f4 chunks=None comp=None attrs={}
- `Dust_Mask` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Dust Mask', '_FillValue': [-128], 'valid_range': [0, 3], 'units': b'1'}
- `Fire_Mask` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Fire Mask', '_FillValue': [-128], 'valid_range': [0, 3], 'units': b'1'}
- `FlagConst` (33,) >f4 chunks=None comp=None attrs={}
- `IceCloudProbability` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Ice Cloud Probability', '_FillValue': [-999.0], 'valid_range': [0.0, 1.0], 'units': b'1'}
- `Latitude` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Latitude', '_FillValue': [-999.0], 'units': b'degrees_north', 'valid_range': [-90.0, 90.0]}
- `Longitude` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Longitude', '_FillValue': [-999.0], 'units': b'degrees_east', 'valid_range': [-180.0, 180.0]}
- `MaxAllSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Maximum observation - RTM for All Sky IR Channels 07,Maximum observation - RTM for All Sky IR Channels 09,Maximum observation - RTM for All Sky IR Channels 11,Maximum observation - RTM for All Sky IR Channels 14,Maximum observation - RTM for All Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MaxClrSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Maximum observation - RTM for Clear Sky IR Channels 07,Maximum observation - RTM for Clear Sky IR Channels 09,Maximum observation - RTM for Clear Sky IR Channels 11,Maximum observation - RTM for Clear Sky IR Channels 14,Maximum observation - RTM for Clear Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MeanAllSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Mean observation - RTM for All Sky IR Channels 07,Mean observation - RTM for All Sky IR Channels 09,Mean observation - RTM for All Sky IR Channels 11,Mean observation - RTM for All Sky IR Channels 14,Mean observation - RTM for All Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MeanClrSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Mean observation - RTM for Clear Sky IR Channels 07,Mean observation - RTM for Clear Sky IR Channels 09,Mean observation - RTM for Clear Sky IR Channels 11,Mean observation - RTM for Clear Sky IR Channels 14,Mean observation - RTM for Clear Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MinAllSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Minimum observation - RTM for All Sky IR Channels 07,Minimum observation - RTM for All Sky IR Channels 09,Minimum observation - RTM for All Sky IR Channels 11,Minimum observation - RTM for All Sky IR Channels 14,Minimum observation - RTM for All Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `MinClrSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Minimum observation - RTM for Clear Sky IR Channels 07,Minimum observation - RTM for Clear Sky IR Channels 09,Minimum observation - RTM for Clear Sky IR Channels 11,Minimum observation - RTM for Clear Sky IR Channels 14,Minimum observation - RTM for Clear Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `PhaseUncertainty` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Uncertainty in cloud phase', '_FillValue': [-999.0], 'valid_range': [0.0, 1.0], 'units': b'1'}
- `ProbClear` () float32 chunks=None comp=None attrs={'long_name': b'Percent of Pixels that passed no test for cloud and passed tests for spatial heterogeneity', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `ProbCloudy` () float32 chunks=None comp=None attrs={'long_name': b'Percent of Pixels that passed a test for cloud and passed a test for cloud edge', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `RTM_Channels` (5,) >f4 chunks=None comp=None attrs={}
- `Rows` (5500,) >f4 chunks=None comp=None attrs={}
- `Smoke_Mask` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Smoke Mask', '_FillValue': [-128], 'valid_range': [0, 3], 'units': b'1'}
- `StartColumn` () int32 chunks=None comp=None attrs={'long_name': b'Start column index', 'units': b'1'}
- `StartRow` () int32 chunks=None comp=None attrs={'long_name': b'Start row index', 'units': b'1'}
- `StdDevAllSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Std Dev observation - RTM for All Sky IR Channels 07,Std Dev observation - RTM for All Sky IR Channels 09,Std Dev observation - RTM for All Sky IR Channels 11,Std Dev observation - RTM for All Sky IR Channels 14,Std Dev observation - RTM for All Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `StdDevClrSkyOBS_RTM` (5,) float32 chunks=None comp=None attrs={'long_name': b'Std Dev observation - RTM for Clear Sky IR Channels 07,Std Dev observation - RTM for Clear Sky IR Channels 09,Std Dev observation - RTM for Clear Sky IR Channels 11,Std Dev observation - RTM for Clear Sky IR Channels 14,Std Dev observation - RTM for Clear Sky IR Channels 15', '_FillValue': [-999.0], 'units': b'Kelvin'}
- `TerminatorPixPercent` () float32 chunks=None comp=None attrs={'long_name': b'Percent of terminator pixels', '_FillValue': [-999.0], 'valid_range': [0.0, 100.0], 'units': b'%'}
- `TotalCloudMaskPixel` () int32 chunks=None comp=None attrs={'long_name': b'Total Number of Cloud Mask Pixels', '_FillValue': [-999], 'units': b'1'}
- `TotalPixel` () int32 chunks=None comp=None attrs={'long_name': b'Total Number of Pixels', '_FillValue': [-999], 'units': b'1'}
- `granule_level_quality_flag` () int64 chunks=None comp=None attrs={'long_name': b'Cloud Mask Granule Level Degradation Quality Flag', 'flag_meanings': b'Missing_Channel_Degradation Missing_Ancillary_SST_Degradation Complete_IR_Failure', 'units': b'1', '_FillValue': [-999], 'valid_range': [0, 63]}
- `x` (5500,) >f4 chunks=None comp=None attrs={}
- `y` (5500,) >f4 chunks=None comp=None attrs={}

### AHI-CPHS: 29 datasets; metadata read 50.3 MB in 48 requests, 5.0 s
- `CloudPhase` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Phase', '_FillValue': [-128], 'valid_range': [0, 5], 'units': b'1'}
- `CloudPhaseAWIPS` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Phase', '_FillValue': [-128], 'valid_range': [0, 5], 'units': b'1'}
- `CloudPhaseFlag` (5500, 5500, 1) int8 chunks=(200, 200, 1) comp=gzip attrs={'long_name': b'Cloud Phase and Type Quality Flag', '_FillValue': [-128], 'valid_range': [0, 1], 'units': b'1'}
- `CloudPhaseFlagAWIPS` (5500, 5500, 1) int8 chunks=(200, 200, 1) comp=gzip attrs={'long_name': b'Cloud Phase and Type Quality Flag', '_FillValue': [-128], 'valid_range': [0, 1], 'units': b'1'}
- `CloudPhaseFlagConst` (1,) >f4 chunks=None comp=None attrs={}
- `CloudPhasePackedConst` (6,) >f4 chunks=None comp=None attrs={}
- `CloudType` (5500, 5500) int8 chunks=(200, 200) comp=gzip attrs={'long_name': b'Cloud Type', '_FillValue': [-128], 'valid_range': [0, 8], 'units': b'1'}
- `CloudTypePacked` (5500, 5500, 6) int8 chunks=(200, 200, 6) comp=gzip attrs={'long_name': b'Cloud Type Diagnostic Flag', '_FillValue': [-128], 'valid_range': [-128, 127], 'units': b'1'}
- `Columns` (5500,) >f4 chunks=None comp=None attrs={}
- `IcePct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of all ice topped clouds', 'units': b'%', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0]}
- `Latitude` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Latitude', '_FillValue': [-999.0], 'units': b'degrees_north', 'valid_range': [-90.0, 90.0]}
- `LiquidWaterPct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of liquid water cloud with an opaque cloud temperature greater than 273K', 'units': b'%', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0]}
- `Longitude` (5500, 5500) float32 chunks=(200, 200) comp=gzip attrs={'long_name': b'Longitude', '_FillValue': [-999.0], 'units': b'degrees_east', 'valid_range': [-180.0, 180.0]}
- `MixedPhasePct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of cloud high probability of containing liquid water and ice near cloud top', 'units': b'%', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0]}
- `NumberofCloudPhase` () int32 chunks=None comp=None attrs={'long_name': b'Number of cloud phase categories', '_FillValue': [-999], 'units': b'1'}
- `NumberofHighQuality` () float32 chunks=None comp=None attrs={'long_name': b'Percent of high quality pixels', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0], 'units': b'1'}
- `NumberofLowQuality` () float32 chunks=None comp=None attrs={'long_name': b'Percent of low quality pixels', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0], 'units': b'1'}
- `NumberofQualFlagVals` () int32 chunks=None comp=None attrs={'long_name': b'Number of quality flag values', '_FillValue': [-999], 'units': b'1'}
- `Rows` (5500,) >f4 chunks=None comp=None attrs={}
- `StartColumn` () int32 chunks=None comp=None attrs={'long_name': b'Start column index', 'units': b'1'}
- `StartRow` () int32 chunks=None comp=None attrs={'long_name': b'Start row index', 'units': b'1'}
- `SuperCooledLiquidWaterPct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of liquid water topped cloud with an opaque cloud temperature less than 273K', 'units': b'%', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0]}
- `TermPixCnt` () int32 chunks=None comp=None attrs={'long_name': b'Terminator pixel count', 'units': b'1', '_FillValue': [-999]}
- `TerminatorPixPct` () float32 chunks=None comp=None attrs={'long_name': b'Percent of terminator pixels', 'units': b'1', 'valid_range': [0.0, 100.0], '_FillValue': [-999.0]}
- `TotPixAtpt` () int32 chunks=None comp=None attrs={'long_name': b'Total pixel number attempted', 'units': b'1', '_FillValue': [-999]}
- `TotalCloudPixels` () int32 chunks=None comp=None attrs={'long_name': b'Total number of detected cloud pixels', 'units': b'1', '_FillValue': [-999]}
- `granule_level_quality_flag` () int64 chunks=None comp=None attrs={'long_name': b'Cloud Phase Granule Level Degradation Quality Flag', 'flag_meanings': b'Missing_Channel_Degradation Missing_Ancillary_SST_Degradation Complete_IR_Failure', 'units': b'1', '_FillValue': [-999], 'valid_range': [0, 63]}
- `x` (5500,) >f4 chunks=None comp=None attrs={}
- `y` (5500,) >f4 chunks=None comp=None attrs={}

### subset AHI-CHGT
```
{"top_level": ["Columns", "Rows", "CldHgtFlgCnst", "x", "y", "StartRow", "StartColumn", "Latitude", "Longitude", "AchaMode", "NumOfQualityFlag", "Shadow_Mask", "Latitude_Pc", "Longitude_Pc", "CldTopTemp", "CldTopTempLow", "CldTopPres", "CldTopPresLow", "CldTopHght", "CldTopEmss", "CldOptDpth", "CloudHgtQF", "CldHgtFlag", "ProcOrder", "Cost", "InverFlag", "TcError", "PcError", "ZcError", "NightTimePixPct", "TerminatorPixPct", "DayTimePixPct", "TotalCloudPixel", "MinCldTopTemp", "MaxCldTopTemp", "MeanCldTopTemp", "StdDevCldTopTemp", "MinCldTopPres", "MaxCldTopPres", "MeanCldTopPres", "StdDevCldTopPres", "MinCldTopHeight", "MaxCldTopHeight", "MeanCldTopHeight", "StdDevCldTopHeight", "ValidRetrPct", "MarginalRetrPct", "AttemptFailRetrPct", "NoRetrAttemptPct", "granule_level_quality_flag", "CldOptDpthAWIPS", "CldTopHghtAWIPS", "CldTopTempAWIPS", "CldTopPresAWIPS", "CloudHgtQFAWIPS"], "total_MB": 1.0, "seconds": 0.1}
```

### subset AHI-CMSK
```
{"top_level": ["Columns", "Rows", "FlagConst", "CldMaskPkedCnst", "RTM_Channels", "x", "y", "StartRow", "StartColumn", "Latitude", "Longitude", "CloudMask", "CloudMaskBinary", "CloudMaskQualFlag", "CloudMaskPackedConstant", "CloudMaskPacked", "granule_level_quality_flag", "Smoke_Mask", "Fire_Mask", "Dust_Mask", "CloudProbability", "ClearProbClear", "Cloudy", "ProbCloudy", "ProbClear", "Clear", "TotalPixel", "TerminatorPixPercent", "TotalCloudMaskPixel", "ClrSkyOBS_RTM", "MinClrSkyOBS_RTM", "MaxClrSkyOBS_RTM", "MeanClrSkyOBS_RTM", "StdDevClrSkyOBS_RTM", "MinAllSkyOBS_RTM", "MaxAllSkyOBS_RTM", "MeanAllSkyOBS_RTM", "StdDevAllSkyOBS_RTM", "PhaseUncertainty", "IceCloudProbability", "CloudMaskBinaryAWIPS", "CloudMaskQualFlagAWIPS"], "total_MB": 1.0, "seconds": 0.1}
```

### subset AHI-CPHS
```
{"top_level": ["Columns", "Rows", "CloudPhaseFlagConst", "CloudPhasePackedConst", "x", "y", "StartRow", "StartColumn", "Latitude", "Longitude", "CloudPhase", "CloudPhaseFlag", "CloudType", "CloudTypePacked", "IcePct", "LiquidWaterPct", "MixedPhasePct", "NumberofCloudPhase", "NumberofHighQuality", "NumberofLowQuality", "NumberofQualFlagVals", "SuperCooledLiquidWaterPct", "TermPixCnt", "TerminatorPixPct", "TotPixAtpt", "TotalCloudPixels", "granule_level_quality_flag", "CloudPhaseAWIPS", "CloudPhaseFlagAWIPS"], "total_MB": 1.0, "seconds": 0.1}
```

## Station history services

- https://codis.cwa.gov.tw/: 200 '<!DOCTYPE html>\n<html lang="zh-TW">\n\n<head>\n    <meta charset="utf-8">\n    <meta http-equiv="X-UA-Compatible" content="IE=edge">\n    <meta name="viewport" content="width=device-width, initial-scale=1" />\n    <!--<link rel="shortcut icon" type="image/png" href="/favicon.ico"/>-->\n    <link rel="short'
- https://codis.cwa.gov.tw/StationData: 200 '<!DOCTYPE html>\n<html lang="zh-TW">\n\n<head>\n    <meta charset="utf-8">\n    <meta http-equiv="X-UA-Compatible" content="IE=edge">\n    <meta name="viewport" content="width=device-width, initial-scale=1" />\n    <!--<link rel="shortcut icon" type="image/png" href="/favicon.ico"/>-->\n    <link rel="short'
- https://sta.colife.org.tw/STA_Weather/v1.0/Things?$filter=name eq 'C2H950'&$expand=Datastreams($select=name,description,unitOfMeasurement,phenomenonTime): 200 '{"@iot.count":1,"value":[{"@iot.selfLink":"https://sta.colife.org.tw/STA_Weather/v1.0/Things(648)","@iot.id":648,"description":"現在天氣觀測報告","name":"C2H950","properties":{"Type":"現在天氣觀測報告","TownName":"中寮鄉","authority":"中央氣象署","stationID":"C2H950","CountyName":"南投縣","stationName":"中寮","StationAltitude":'
- https://sta.colife.org.tw/STA_Weather/v1.0/Things?$filter=name eq '467530'&$expand=Datastreams($select=name,description,unitOfMeasurement,phenomenonTime): 200 '{"@iot.count":1,"value":[{"@iot.selfLink":"https://sta.colife.org.tw/STA_Weather/v1.0/Things(531)","@iot.id":531,"description":"現在天氣觀測報告","name":"467530","properties":{"Type":"現在天氣觀測報告","TownName":"阿里山鄉","authority":"中央氣象署","stationID":"467530","CountyName":"嘉義縣","stationName":"阿里山","StationAltitude'
- https://sta.colife.org.tw/STA_Weather/v1.0/Things?$filter=name eq 'C0UB90'&$expand=Datastreams($select=name,description,unitOfMeasurement,phenomenonTime): 200 '{"@iot.count":0,"value":[]}'
- C2H950 datastreams: ['Weather', 'DailyExtremeHighAirTemperature', 'DailyExtremeLowAirTemperature', 'DailyExtremeLowAirTemperatureTime', 'DailyExtremeHighAirTemperatureTime', 'Max10MinAverageWindSpeed', 'Max10MinAverageWindDirection', 'SunshineDuration', 'VisibilityDescription', 'RelativeHumidity', 'Precipitation', 'WindDirection', 'WindSpeed', 'PeakGustSpeed', 'AirTemperature', 'PeakGustDirection', 'PeakGustTime', 'AirPressure', 'UVIndex', 'Max10MinAverageWindTime']
- Weather 2026-04-05: HTTP 200, 0 obs, first []
- Weather 2026-10-15: HTTP 200, 0 obs, first []
- Weather 2026-12-05: HTTP 200, 11 obs, first [{'phenomenonTime': '2026-12-05T04:10:00Z', 'result': '晴'}, {'phenomenonTime': '2026-12-05T04:20:00Z', 'result': '晴'}]
- DailyExtremeHighAirTemperature 2026-04-05: HTTP 200, 0 obs, first []
- DailyExtremeHighAirTemperature 2026-10-15: HTTP 200, 0 obs, first []
- DailyExtremeHighAirTemperature 2026-12-05: HTTP 200, 11 obs, first [{'phenomenonTime': '2026-12-05T04:10:00Z', 'result': 28.8}, {'phenomenonTime': '2026-12-05T04:20:00Z', 'result': 28.9}]
