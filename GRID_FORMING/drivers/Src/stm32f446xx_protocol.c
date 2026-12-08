/*
 * stm32f446xx_protocol.c
 *
 *  Created on: Nov 14, 2025
 *      Author: jtlopez
 */

#include <string.h>

#include "stm32f446xx_protocol.h"

static USART_Handle_t USARTxHandle;

static TIM_Handle_t TIMxHandle;			//Interrupt Timer for sending Heartbeat

static DMA_Handle_t DMAx_TXHandle;		//DMA USART	sending packages

static DMA_Handle_t DMAx_RXHandle;		//DMA USART receive packages

static const volatile uint8_t *pStatus;
static uint8_t *pFrequency;

uint8_t heartbeat_package[7];
enum
{
    TELEMETRY_SAMPLE_SIZE = 6,
    TELEMETRY_BATCH_SIZE = 8,
    TELEMETRY_QUEUE_CAPACITY = 16,
    TELEMETRY_HEADER_SIZE = 3 + sizeof(uint32_t),
};

/* $Q, sample count, first sample's big-endian timestamp, then packed ADC counts. */
static uint8_t telemetry_tx_buffer[TELEMETRY_HEADER_SIZE + TELEMETRY_BATCH_SIZE * TELEMETRY_SAMPLE_SIZE] =
    {'$', 'Q', TELEMETRY_BATCH_SIZE};

typedef struct
{
    uint16_t adc_values[4];
    float elapsed_time;
} TelemetrySample;

static TelemetrySample telemetry_queue[TELEMETRY_QUEUE_CAPACITY];
static uint8_t telemetry_read_index;
static uint8_t telemetry_write_index;
static volatile uint8_t telemetry_sample_count;

/* $C followed by four big-endian (scale, offset) float pairs in V, C, F, D order. */
static uint8_t adc_calibration_package[2 + 8 * sizeof(uint32_t)] = {'$', 'C'};
static volatile uint8_t adc_calibration_requested;
#define PROTOCOL_CMD_ADC_CALIBRATION 0x05

uint8_t receive_data[3];

volatile uint8_t dma_ready;				//Flag DMA Ready to use (Free)
uint8_t heartbeat_status;		//Flag HeatBeat send request

#define DMA_TR_NONE			0
#define DMA_TR_TELEMETRY	1
#define DMA_TR_HEARTBEAT	2
#define DMA_TR_ADC_CALIBRATION	3

uint8_t dma_transfer_mode = DMA_TR_NONE;	//Flag DMA Transfer Mode (Transfering Telemetry or HeartBeat)

static void Protocol_WriteFloat(uint8_t *payload, float value)
{
    uint32_t bits;
    memcpy(&bits, &value, sizeof(bits));
    payload[0] = (uint8_t)(bits >> 24);
    payload[1] = (uint8_t)(bits >> 16);
    payload[2] = (uint8_t)(bits >> 8);
    payload[3] = (uint8_t)bits;
}

USART_RegDef_t *usart[] = {USART1,USART2,USART3,UART4,UART5,USART6};

uint8_t dma_usart_stream[6][2] = {{7,5},{6,5},{3,1},{4,2},{7,0},{6,1}};
uint8_t irq_dma1_stream[] = {IRQ_NO_DMA1_STREAM0,IRQ_NO_DMA1_STREAM1,IRQ_NO_DMA1_STREAM2,IRQ_NO_DMA1_STREAM3, IRQ_NO_DMA1_STREAM4, IRQ_NO_DMA1_STREAM5, IRQ_NO_DMA1_STREAM6,IRQ_NO_DMA1_STREAM7};
uint8_t irq_dma2_stream[] = {IRQ_NO_DMA2_STREAM0,IRQ_NO_DMA2_STREAM1,IRQ_NO_DMA2_STREAM2,IRQ_NO_DMA2_STREAM3, IRQ_NO_DMA2_STREAM4, IRQ_NO_DMA2_STREAM5, IRQ_NO_DMA2_STREAM6,IRQ_NO_DMA2_STREAM7};

uint8_t irq_tx,irq_rx;

uint8_t irq_tim[] = {IRQ_NO_TIM1_UP_TIM10,IRQ_NO_TIM2,IRQ_NO_TIM3,IRQ_NO_TIM4,IRQ_NO_TIM5,IRQ_NO_TIM6_DAC,IRQ_NO_TIM7,IRQ_NO_TIM8_UP_TIM13};
TIM_RegDef_t* timers[] = {TIM1,TIM2,TIM3,TIM4,TIM5,TIM6,TIM7,TIM8};

/**
 * @fn				AltFunModeUSART
 *
 * @brief			-Returns alternative function mode for given usart on given port
 *
 * @param[in]		usart_n -USART index number @usart
 * @param[in]		pGPIOx -Base address of the GPIO port 
 *
 * @return			-7 or 8
 *
 * @note			-Index of USART1 is 0
 * 
 * @callby			USARTx_GPIOInits
 * 
 */
uint8_t AltFunModeUSART(uint8_t usart_n, GPIO_RegDef_t *pGPIOx)
{
	if(pGPIOx == GPIOA || pGPIOx == GPIOB || GPIOC || GPIOD || GPIOE || GPIOG)
	{
		if( usart_n < 3) return 7;
		return 8;
	}
}

/**
 * @fn				USARTx_GPIOInits
 *
 * @brief			-Configures given pins of given port for given USART
 *
 * @param[in]		usart_n -USART index number @usart
 * @param[in]		pGPIOx_TX -Base address of the GPIO port for USART TX 
 * @param[in]		pGPIOx_RX -Base address of the GPIO port for USART RX 
 * @param[in]		Pin_TX -Pin number for USART TX
 * @param[in]		Pin_RX -Pin number for USART RX
 *
 * @return			-none
 *
 * @note			-none
 * 
 * @callby			ProtocolInit
 * 
 * @calls			AltFunModeUSART
 * 					GPIO_Init
 */
void USARTx_GPIOInits(uint8_t usart_n, GPIO_RegDef_t *pGPIOx_TX, GPIO_RegDef_t *pGPIOx_RX, uint8_t Pin_TX, uint8_t Pin_RX)
{
	//GPIO TX
	GPIO_Handle_t USARTxpin;
	USARTxpin.pGPIOx = pGPIOx_TX;
	USARTxpin.GPIO_PinConfig.GPIO_PinMode = GPIO_MODE_ALTFN;
	USARTxpin.GPIO_PinConfig.GPIO_PinAltFunMode = AltFunModeUSART(usart_n,pGPIOx_TX);
	USARTxpin.GPIO_PinConfig.GPIO_PinOPType = GPIO_OP_TYPE_PP;
	USARTxpin.GPIO_PinConfig.GPIO_PinSpeed = GPIO_SPEED_FAST;
	USARTxpin.GPIO_PinConfig.GPIO_PinPuPdControl = GPIO_NO_PUPD;
	//TX
	USARTxpin.GPIO_PinConfig.GPIO_PinNumber = Pin_TX;
	GPIO_Init(&USARTxpin);
	if(pGPIOx_TX != pGPIOx_RX)
	{
		USARTxpin.pGPIOx = pGPIOx_RX;
		USARTxpin.GPIO_PinConfig.GPIO_PinMode = GPIO_MODE_ALTFN;
		USARTxpin.GPIO_PinConfig.GPIO_PinAltFunMode = AltFunModeUSART(usart_n,pGPIOx_RX);
		USARTxpin.GPIO_PinConfig.GPIO_PinOPType = GPIO_OP_TYPE_PP;
		USARTxpin.GPIO_PinConfig.GPIO_PinSpeed = GPIO_SPEED_FAST;
		USARTxpin.GPIO_PinConfig.GPIO_PinPuPdControl = GPIO_NO_PUPD;
	}
	//RX
	USARTxpin.GPIO_PinConfig.GPIO_PinNumber = Pin_RX;
	GPIO_Init(&USARTxpin);
}

/**
 * @fn				USARTx_Inits
 *
 * @brief			-Configures given USART
 *
 * @param[in]		pUSARTx -Base address of the USART peripheral
 *
 * @return			-none
 *
 * @note			-USART is configure to use DMA
 * 
 * @callby			ProtocolInit
 * 
 * @calls			USART_Init
 */
void USARTx_Inits(USART_RegDef_t *pUSARTx)
{
	USARTxHandle.pUSARTx = pUSARTx;
	USARTxHandle.USARTConfig.USART_Baud = 2200000;
	USARTxHandle.USARTConfig.USART_HWFlowControl = USART_HW_FC_NONE;
	USARTxHandle.USARTConfig.USART_Mode = USART_MODE_TX_RX;
	USARTxHandle.USARTConfig.USART_NoOfStopBits = USART_1_STOPBITS;
	USARTxHandle.USARTConfig.USART_ParityControl = USART_PARITY_DISABLE;
	USARTxHandle.USARTConfig.USART_WordLength = USART_WLEN_8BITS;
	USARTxHandle.USARTConfig.USART_DMA = USART_DMA_TX_RX;

	USART_Init(&USARTxHandle);
}

/**
 * @fn				USARTx_DMAx
 *
 * @brief			-Returns DMA for given USART index number
 *
 * @param[in]		usart_n -USART index number @usart
 *
 * @return			-DMA1 or DMA2
 *
 * @note			-none
 * 
 * @callby			DMAx_Inits
 */
DMA_RegDef_t* USARTx_DMAx(uint8_t usart_n)
{
	if(usart_n < 5 || usart_n > 0) return DMA1;
	return DMA2;
}

/**
 * @fn				USART_DMA_Channel
 *
 * @brief			-Returns DMA channel for given USART index number
 *
 * @param[in]		usart_n -USART index number @usart
 *
 * @return			-DMA CHANNEL 4 or DMA CHANNEL 5
 *
 * @note			-none
 * 
 * @callby			DMAx_Inits
 */
uint8_t USART_DMA_Channel(uint8_t usart_n)
{
	if(usart_n < 5) return DMA_CHANNEL_4;
	return DMA_CHANNEL_5;
}

/**
 * @fn				DMA_IRQ_USART
 *
 * @brief			-Choose IRQ Number for DMA Stream of TX and RX for given USART number index
 *
 * @param[in]		usart_n -USART index number @usart
 *
 * @return			-none
 *
 * @note			-none
 * 
 * @callby			DMAx_Inits
 */
void DMA_IRQ_USART(uint8_t usart_n)
{
	irq_tx = irq_dma2_stream[dma_usart_stream[usart_n][0]];
	irq_rx = irq_dma2_stream[dma_usart_stream[usart_n][1]];
	if(usart_n < 5 || usart_n > 0)
	{
		irq_tx = irq_dma1_stream[dma_usart_stream[usart_n][0]];
		irq_rx = irq_dma1_stream[dma_usart_stream[usart_n][1]];
	}
}

/**
 * @fn				DMAx_Inits
 *
 * @brief			Configure DMA for USART TX and RX, also set address for RX and configure DMA interruptions
 *
 * @param			usart_n -USART index number @usart
 *
 * @return			-none
 *
 * @note			-Address for TX is not set because it changes depending of the package sent
 * 
 * @callby			ProtocolInit
 * 
 * @calls			USARTx_DMAx
 * 					USART_DMA_Channel
 * 					DMA_Init
 * 					DMA_SetAddresses
 * 					DMA_IRQ_USART
 * 					DMA_IRQInterruptConfig
 * 					DMA_IRQPriorityConfig
 * 					
 */
void DMAx_Inits(uint8_t usart_n)
{
	//DMA TX for USARTx
	DMAx_TXHandle.pDMAx = USARTx_DMAx(usart_n);
	DMAx_TXHandle.DMA_stream = dma_usart_stream[usart_n][0];
	DMAx_TXHandle.DMA_Config.DMA_Channel = USART_DMA_Channel(usart_n);
	DMAx_TXHandle.DMA_Config.DMA_Direction = DMA_DIR_MEM_TO_PERIPH;
	DMAx_TXHandle.DMA_Config.DMA_Priority = DMA_PRIORITY_MEDIUM;
	DMAx_TXHandle.DMA_Config.DMA_MemDataSize = DMA_DATA_SIZE_BYTE;
	DMAx_TXHandle.DMA_Config.DMA_PeriphDataSize = DMA_DATA_SIZE_BYTE;
	DMAx_TXHandle.DMA_Config.DMA_MemInc = ENABLE;
	DMAx_TXHandle.DMA_Config.DMA_PeriphInc = DISABLE;
	DMAx_TXHandle.DMA_Config.DMA_FIFOMode = DMA_FIFO_MODE_DISABLED;
	DMAx_TXHandle.DMA_Config.DMA_FIFOThreshold = 0;
	DMAx_TXHandle.DMA_Config.DMA_Mode = DMA_MODE_NORMAL;
	DMAx_TXHandle.DMA_Config.DMA_TransferIT = ENABLE;
	DMAx_TXHandle.BufferSize = 4;

	DMA_Init(&DMAx_TXHandle);

	//DMA RX for USARTx
	DMAx_RXHandle.pDMAx = USARTx_DMAx(usart_n);
	DMAx_RXHandle.DMA_stream = dma_usart_stream[usart_n][1];
	DMAx_RXHandle.DMA_Config.DMA_Channel = USART_DMA_Channel(usart_n);
	DMAx_RXHandle.DMA_Config.DMA_Direction = DMA_DIR_PERIPH_TO_MEM;
	DMAx_RXHandle.DMA_Config.DMA_MemDataSize = DMA_DATA_SIZE_BYTE;
	DMAx_RXHandle.DMA_Config.DMA_PeriphDataSize = DMA_DATA_SIZE_BYTE;
	DMAx_RXHandle.DMA_Config.DMA_MemInc = ENABLE;
	DMAx_RXHandle.DMA_Config.DMA_PeriphInc = DISABLE;
	DMAx_RXHandle.DMA_Config.DMA_FIFOMode = DMA_FIFO_MODE_DISABLED;
	DMAx_RXHandle.DMA_Config.DMA_FIFOThreshold = 0;
	DMAx_RXHandle.DMA_Config.DMA_Mode = DMA_MODE_NORMAL;
	DMAx_RXHandle.DMA_Config.DMA_TransferIT = ENABLE;
	DMAx_RXHandle.BufferSize = 3;

	memset(receive_data, 0, DMAx_RXHandle.BufferSize);

	DMA_Init(&DMAx_RXHandle);
	DMA_SetAddresses(&DMAx_RXHandle, (void*)&USARTxHandle.pUSARTx->DR, (void*)receive_data);

	DMA_IRQ_USART(usart_n);

	DMA_IRQInterruptConfig(irq_tx,ENABLE);
	DMA_IRQPriorityConfig(irq_tx,NVIC_IRQ_PRI1);

	DMA_IRQInterruptConfig(irq_rx,ENABLE);
	DMA_IRQPriorityConfig(irq_rx,NVIC_IRQ_PRI1);
}

/**
 * @fn				ProtocolInit
 *
 * @brief			-Use functions to configure GPIOs pins, USART, DMA. Set structure for telemetry & heartbeat package. Set directions for packages values 
 *
 * @param[in]		pUSARTx -Base address of the USART peripheral
 * @param[in]		pGPIOx_TX -Base address of the GPIO port for USART TX
 * @param[in]		pGPIOx_RX -Base address of the GPIO port for USART RX
 * @param[in]		Pin_TX -Pin number for USART TX
 * @param[in]		Pin_RX -Pin number for USART RX
 * @param[in]		Buffer_heartbeat -Buffer for values in heartbeart package
 *
 * @return			-none
 *
 * @note			-none
 * 
 * @calls			USARTx_GPIOInits
 * 					USARTx_Inits
 * 					DMAx_Inits
 */
void ProtocolInit(USART_RegDef_t *pUSARTx, GPIO_RegDef_t *pGPIOx_TX, GPIO_RegDef_t *pGPIOx_RX , uint8_t Pin_TX, uint8_t Pin_RX, uint8_t *Buffer_heartbeat)
{
	uint8_t usart_n;
	for(usart_n = 0; pUSARTx != usart[usart_n]; usart_n++);
	USARTx_GPIOInits(usart_n, pGPIOx_TX, pGPIOx_RX, Pin_TX, Pin_RX);
	USARTx_Inits(pUSARTx);
	DMAx_Inits(usart_n);

	/*HeartBeat Package Stucture*/
	heartbeat_package[0] = '$';
	heartbeat_package[1] = 'S';
	heartbeat_package[2] = 4;
	heartbeat_package[5] = 0;
	heartbeat_package[6] = 0;

	pStatus = &Buffer_heartbeat[0];
	pFrequency = &Buffer_heartbeat[1];
}

/**
 * @fn				TIM_IRQ
 *
 * @brief			-Choose IRQ Number for DMA Stream of given Timer
 *
 * @param[in]		pTIMx -Base address of the TIM peripheral
 *
 * @return			-none
 *
 * @note			-Address for TX is not set because it changes depending of the package sent
 */
uint8_t TIM_IRQ(TIM_RegDef_t *pTIMx)
{
	uint8_t timer;
	for(timer = 0; pTIMx != timers[timer]; timer++);
	return irq_tim[timer];
}

/**
 * @fn				Protocol_TIMInit
 *
 * @brief			-Configure interrupt timer of heartbeat package for given timer
 *
 * @param[in]		pTIMx -Base address of the TIM peripheral
 *
 * @return			-none
 *
 * @note			-Address for TX is not set because it changes depending of the package sent
 * 
 * @Requirements	7.3.2 [10]
 * 
 * @calls			TIM_Init
 * 					TIM_IRQInterruptConfig
 * 					TIM_IRQPriorityConfig
 * 
 */
void Protocol_TIMInit(TIM_RegDef_t *pTIMx)
{
	TIMxHandle.pTIMx = pTIMx;
	TIMxHandle.TIM_Config.TIM_AutoReloadPreload = TIM_ARPE_ENABLE;
	TIMxHandle.TIM_Config.TIM_CLKDivision = TIM_CKD_DIV1;
	TIMxHandle.TIM_Config.TIM_CNTMode = TIM_UPCOUNT_MODE;
	TIMxHandle.TIM_Config.TIM_Frequency = 1;
	TIMxHandle.TIM_Config.TIM_IntEnable = TIM_IT_ENABLE;
	TIMxHandle.TIM_Config.TIM_MasterModeSel = TIM_MMS_UPDATE;

	TIM_Init(&TIMxHandle);

	TIM_IRQInterruptConfig(TIM_IRQ(pTIMx),ENABLE);
	TIM_IRQPriorityConfig(TIM_IRQ(pTIMx),NVIC_IRQ_PRI15);
}

/**
 * @fn				Protocol_Start
 *
 * @brief			-Enable USART of protocol, Start DMA transfer of receive packages and timer of heartbeat package.
 * 
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-none
 * 
 * @calls			USART_PeripheralControl
 * 					DMA_StartTransfer
 * 					TIM_Start
 * 
 */
void Protocol_Start(void)
{
	USART_PeripheralControl(USARTxHandle.pUSARTx, ENABLE);
	DMA_StartTransfer(&DMAx_RXHandle);
	TIM_Start(&TIMxHandle);
	dma_ready = ENABLE;
}

/**
 * @fn				Protocol_HeartBeat_EN
 *
 * @brief			-Enable Flag HeartBeat send request
 * 
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-none
 */
void Protocol_HeartBeat_EN(void)
{
	heartbeat_status = ENABLE;
}

/**
 * @fn				Protocol_HeartBeat
 *
 * @brief			-Sends HeartBeat package in USART through DMA
 * 
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-none
 * 
 * @calls			USART_ClearFlag
 * 					DMA_SetAddresses
 * 					DMA_ConfigureBuffer
 * 					DMA_StartTransfer
 * 
 */
void Protocol_HeartBeat(void)
{
	if(dma_ready == DISABLE) return;
	if(heartbeat_status == DISABLE) return;
	USART_ClearFlag(USARTxHandle.pUSARTx, USART_TC_FLAG);
	heartbeat_package[3] = *pStatus;
	heartbeat_package[4] = *pFrequency;

	dma_ready = DISABLE;
	dma_transfer_mode = DMA_TR_HEARTBEAT;

	DMA_SetAddresses(&DMAx_TXHandle, (void*)heartbeat_package, (void*)&USARTxHandle.pUSARTx->DR);
	DMA_ConfigureBuffer(&DMAx_TXHandle, 7);
	DMA_StartTransfer(&DMAx_TXHandle);
}

uint8_t Protocol_ADCCalibrationPending(void)
{
    return adc_calibration_requested && dma_ready != DISABLE;
}

void Protocol_ADCCalibration(const float scales[4], const float offsets[4])
{
    if (!Protocol_ADCCalibrationPending()) return;

    adc_calibration_requested = 0;
    uint8_t *payload = &adc_calibration_package[2];
    for (uint8_t channel = 0; channel < 4; channel++)
    {
        Protocol_WriteFloat(payload, scales[channel]);
        payload += sizeof(uint32_t);
        Protocol_WriteFloat(payload, offsets[channel]);
        payload += sizeof(uint32_t);
    }

    USART_ClearFlag(USARTxHandle.pUSARTx, USART_TC_FLAG);
    dma_ready = DISABLE;
    dma_transfer_mode = DMA_TR_ADC_CALIBRATION;
    DMA_SetAddresses(&DMAx_TXHandle, (void*)adc_calibration_package, (void*)&USARTxHandle.pUSARTx->DR);
    DMA_ConfigureBuffer(&DMAx_TXHandle, sizeof(adc_calibration_package));
    DMA_StartTransfer(&DMAx_TXHandle);
}

void Protocol_QueueTelemetry(const uint16_t adc_values[4], float elapsed_time)
{
    TelemetrySample *sample = &telemetry_queue[telemetry_write_index];
    memcpy(sample->adc_values, adc_values, sizeof(sample->adc_values));
    sample->elapsed_time = elapsed_time;
    telemetry_write_index = (telemetry_write_index + 1) % TELEMETRY_QUEUE_CAPACITY;

    if (telemetry_sample_count == TELEMETRY_QUEUE_CAPACITY)
    {
        telemetry_read_index = (telemetry_read_index + 1) % TELEMETRY_QUEUE_CAPACITY;
    }
    else
    {
        telemetry_sample_count++;
    }
}

void Protocol_ClearTelemetry(void)
{
    uint32_t primask;
    __asm volatile ("mrs %0, primask\n\tcpsid i" : "=r" (primask) :: "memory");
    telemetry_read_index = telemetry_write_index;
    telemetry_sample_count = 0;
    __asm volatile ("msr primask, %0" :: "r" (primask) : "memory");
}

static void Protocol_WriteSample(uint8_t *payload, const TelemetrySample *sample)
{
    for (uint8_t pair = 0; pair < 2; pair++)
    {
        uint16_t first = sample->adc_values[pair * 2];
        uint16_t second = sample->adc_values[pair * 2 + 1];
        payload[0] = (uint8_t)(first >> 4);
        payload[1] = (uint8_t)((first << 4) | (second >> 8));
        payload[2] = (uint8_t)second;
        payload += 3;
    }
}

void Protocol_Telemetry(void)
{
    if (dma_ready == DISABLE || telemetry_sample_count < TELEMETRY_BATCH_SIZE) return;

    TelemetrySample batch[TELEMETRY_BATCH_SIZE];
    uint32_t primask;
    /* Copy out of the ring before TIM2 can overwrite any of these entries. */
    __asm volatile ("mrs %0, primask\n\tcpsid i" : "=r" (primask) :: "memory");
    if (telemetry_sample_count < TELEMETRY_BATCH_SIZE)
    {
        __asm volatile ("msr primask, %0" :: "r" (primask) : "memory");
        return;
    }

    for (uint8_t index = 0; index < TELEMETRY_BATCH_SIZE; index++)
    {
        batch[index] = telemetry_queue[telemetry_read_index];
        telemetry_read_index = (telemetry_read_index + 1) % TELEMETRY_QUEUE_CAPACITY;
    }
    telemetry_sample_count -= TELEMETRY_BATCH_SIZE;
    dma_ready = DISABLE;
    dma_transfer_mode = DMA_TR_TELEMETRY;
    __asm volatile ("msr primask, %0" :: "r" (primask) : "memory");

    /* This buffer belongs to the transfer until the TX completion interrupt. */
    Protocol_WriteFloat(&telemetry_tx_buffer[3], batch[0].elapsed_time);
    for (uint8_t index = 0; index < TELEMETRY_BATCH_SIZE; index++)
    {
        Protocol_WriteSample(&telemetry_tx_buffer[TELEMETRY_HEADER_SIZE + index * TELEMETRY_SAMPLE_SIZE],
                             &batch[index]);
    }

    USART_ClearFlag(USARTxHandle.pUSARTx, USART_TC_FLAG);
    DMA_SetAddresses(&DMAx_TXHandle, (void*)telemetry_tx_buffer, (void*)&USARTxHandle.pUSARTx->DR);
    DMA_ConfigureBuffer(&DMAx_TXHandle, sizeof(telemetry_tx_buffer));
    DMA_StartTransfer(&DMAx_TXHandle);
}

/**
 * @fn				Protocol_DecodeRX
 *
 * @brief			-Decodes value in command package and forwards to execute function
 *
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-executeCommand function contents aren't declare in this file
 * 
 * @callby			DMA_ApplicationEventCallback
 * 
 * @calls			executeCommand
 */
void Protocol_DecodeRX(void)
{
	if(receive_data[0] == '$' && receive_data[1] == 'X')
	{
        if (receive_data[2] == PROTOCOL_CMD_ADC_CALIBRATION)
        {
            adc_calibration_requested = 1;
        }
        else
        {
            executeCommand(receive_data[2]);
        }
	}
	memset(receive_data, 0, DMAx_RXHandle.BufferSize);

	DMA_StopTransfer(&DMAx_RXHandle);
	DMA_StartTransfer(&DMAx_RXHandle);
}

/**
 * @fn				DMA_ApplicationEventCallback
 *
 * @brief			-If Event is from package sent: Enable DMA Free and disable Flag of requested package of DMA Transfer Mode, and free Transfer Mode
 * 					-If Event is from package receive: Decode Package
 *
 * @param[in]		pDMAHandle -Handling Structure of the DMA peripheral
 * @param[in]		ApEv -Application Event
 *
 * @return			-none
 *
 * @note			-none
 * 
 * @calls			DMA_StopTransfer
 * 					Protocol_DecodeRx
 */
void DMA_ApplicationEventCallback(DMA_Handle_t *pDMAHandle, uint8_t ApEv)
{
	if(ApEv == DMA_EVENT_TCIF_CMPLT)
	{
		if(pDMAHandle->DMA_stream == 6)
		{
			DMA_StopTransfer(&DMAx_TXHandle);
			dma_ready = ENABLE;
			if(dma_transfer_mode == DMA_TR_HEARTBEAT)
			{
				heartbeat_status = DISABLE;
			}
			dma_transfer_mode = DMA_TR_NONE;
		}
		if(pDMAHandle->DMA_stream == 5)
		{
			Protocol_DecodeRX();
		}
	}
}

/**
 * @fn				executeCommand
 *
 * @brief			-Gets Calls when a new command is decoded
 *
 * @param[in]		comand -Command value
 *
 * @return			-none
 *
 * @note			-The content is expected to be handle outside of this file
 */
__weak void executeCommand(uint8_t command)
{
	/*Expect to complete in main.c*/
}

/**
 * @fn				Protocol_TIMx_IRQHandling
 *
 * @brief			-Generic function for timer IRQ handling
 *
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-This functions is to be called on the true IRQHandling for the timer used
 * 
 * @calls			TIM_IRQHandling
 */
void Protocol_TIMx_IRQHandling(void)
{
	TIM_IRQHandling(&TIMxHandle);
}

/**
 * @fn				Protocol_DMAx_TX_IRQHandling
 *
 * @brief			-Generic function for DMA stream IRQ handling of USART TX
 *
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-This functions is to be called on the true IRQHandling for the DMA stream used for USART TX
 * 
 * @calls			DMA_IRQHandling
 */
void Protocol_DMAx_TX_IRQHandling(void)
{
	DMA_IRQHandling(&DMAx_TXHandle);
}

/**
 * @fn				Protocol_DMAx_RX_IRQHandling
 *
 * @brief			-Generic function for DMA stream IRQ handling of USART RX
 *
 * @param[in]		-none
 *
 * @return			-none
 *
 * @note			-This functions is to be called on the true IRQHandling for the DMA stream used for USART RX
 * 
 * @calls			DMA_IRQHandling
 */
void Protocol_DMAx_RX_IRQHandling(void)
{
	DMA_IRQHandling(&DMAx_RXHandle);
}
